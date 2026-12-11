"""Timeline model and disk-backed render engine. All project times are 48 kHz frames."""
import copy
import json
import math
import os
import subprocess
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
import numpy as np
import soundfile as sf
import sounddevice as sd

RATE = 48000

def uid():
    return uuid.uuid4().hex


def new_track(name):
    return {'id':uid(),'name':name,'muted':False,'clips':[]}


def new_project():
    return {'version':2,'rate':RATE,'tracks':[new_track(f'Дорожка {i+1}') for i in range(3)],'cursor':0,'zoom':70.,'scroll':0}


class Project:
    def __init__(self,data=None):
        self.data=data or new_project()
        self.undo_stack=[]
        self.redo_stack=[]
        self.revision=0

    @property
    def tracks(self):
        return self.data['tracks']

    def locate(self,clip_id):
        for ti,t in enumerate(self.tracks):
            for c in t['clips']:
                if c['id']==clip_id:
                    return ti,c
        return None,None

    def checkpoint(self):
        self.undo_stack.append(copy.deepcopy(self.data))
        if len(self.undo_stack)>100:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.revision+=1

    def undo(self):
        if not self.undo_stack:
            return False
        self.redo_stack.append(copy.deepcopy(self.data))
        self.data=self.undo_stack.pop()
        self.revision+=1
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self.undo_stack.append(copy.deepcopy(self.data))
        self.data=self.redo_stack.pop()
        self.revision+=1
        return True

    def fits(self,track,start,length,ignore=None):
        if start<0 or length<1 or not 0<=track<len(self.tracks):
            return False
        end=start+length
        return not any(c['id']!=ignore and start<c['start']+c['length'] and end>c['start'] for c in self.tracks[track]['clips'])

    def delete(self,clip_id):
        ti,c=self.locate(clip_id)
        if c:
            self.checkpoint()
            self.tracks[ti]['clips'].remove(c)
            return True
        return False

    def edit(self,clip_id,target,start,source_in,length):
        ti,c=self.locate(clip_id)
        if c is None or source_in<0 or source_in+length>c['source_frames'] or not self.fits(target,start,length,clip_id):
            return False
        if (ti,c['start'],c['in'],c['length'])==(target,start,source_in,length):
            return True
        self.checkpoint()
        self.tracks[ti]['clips'].remove(c)
        c.update(start=int(start),**{'in':int(source_in),'length':int(length)})
        self.tracks[target]['clips'].append(c)
        return True

    def safe_track(self,preferred,start,length,ignore=None):
        if self.fits(preferred,start,max(1,length),ignore):
            return preferred
        # First free lane below requested one; append when necessary.
        for ti in range(preferred+1,len(self.tracks)):
            if self.fits(ti,start,max(1,length),ignore):
                return ti
        self.tracks.append(new_track(f'Дорожка {len(self.tracks)+1}'))
        return len(self.tracks)-1

    def end(self,audible=True):
        return max((c['start']+c['length'] for t in self.tracks if not audible or not t['muted'] for c in t['clips']),default=0)


def peak_file(path):
    return Path(str(path)+'.peaks.npz')


def peaks_for(path):
    path=Path(path)
    stat=path.stat()
    cache=peak_file(path)
    if cache.exists():
        try:
            with np.load(cache,allow_pickle=False) as z:
                if int(z['size'])==stat.st_size and int(z['mtime'])==stat.st_mtime_ns:
                    return z['peaks'].copy(),int(z['frames']),int(z['rate'])
        except Exception:
            pass
    values=[]
    with sf.SoundFile(str(path)) as f:
        frames,rate=len(f),f.samplerate
        for block in f.blocks(blocksize=1024,dtype='float32',always_2d=True):
            values.append((float(block.min()),float(block.max())))
    peaks=np.asarray(values,dtype=np.float32).reshape(-1,2)
    try:
        np.savez_compressed(cache,peaks=peaks,frames=frames,rate=rate,size=stat.st_size,mtime=stat.st_mtime_ns)
    except OSError:
        pass
    return peaks,frames,rate


def protect(signal):
    """Deterministic sample-wise soft knee, identical for live playback and export."""
    magnitude=np.abs(signal)
    return np.where(magnitude<=.9,signal,np.sign(signal)*(.9+.1*np.tanh((magnitude-.9)/.1))).astype('float32')


class Mixer:
    def __init__(self,data):
        self.clips=[copy.deepcopy(c) for t in data['tracks'] if not t['muted'] for c in t['clips']]
        self.files={}
        self.end=max((c['start']+c['length'] for c in self.clips),default=0)

    def read(self,start,count):
        mix=np.zeros(count,dtype='float32')
        for c in self.clips:
            a=max(start,c['start']);b=min(start+count,c['start']+c['length'])
            if b<=a:
                continue
            path=c['path']
            if path not in self.files:
                self.files[path]=sf.SoundFile(path)
            f=self.files[path]
            # Exact project sample positions, independent of render block boundaries.
            positions=(np.arange(b-a,dtype=np.float64)+(a-c['start']+c['in']))*(f.samplerate/RATE)
            lo=int(math.floor(positions[0]))
            hi=min(len(f),int(math.floor(positions[-1]))+2)
            f.seek(min(lo,len(f)))
            block=f.read(max(0,hi-lo),dtype='float32',always_2d=True)
            if not len(block):
                continue
            mono=block.mean(axis=1)
            rendered=np.interp(positions-lo,np.arange(len(mono)),mono).astype('float32')
            mix[a-start:b-start]+=rendered
        return protect(mix)

    def close(self):
        for f in self.files.values():
            f.close()
        self.files.clear()


class ProjectPlayer:
    def __init__(self):
        self.thread=None
        self.cancel=threading.Event()
        self.position=0
        self.error=''

    @property
    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def stop(self):
        self.cancel.set()
        if self.thread:
            self.thread.join()
        self.thread=None

    def play(self,data,start):
        self.stop()
        self.cancel.clear()
        self.error=''
        self.position=start
        snapshot=copy.deepcopy(data)
        def run():
            mixer=Mixer(snapshot)
            try:
                with sd.OutputStream(samplerate=RATE,channels=1,dtype='float32',blocksize=1024) as output:
                    while not self.cancel.is_set() and self.position<mixer.end:
                        count=min(1024,mixer.end-self.position)
                        output.write(mixer.read(self.position,count).reshape(-1,1))
                        self.position+=count
            except Exception as exc:
                self.error=str(exc)
            finally:
                mixer.close()
        self.thread=threading.Thread(target=run,daemon=True)
        self.thread.start()


def ensure_render_folders(root):
    root=Path(root)
    for fmt in ('wav','mp3'):
        (root/('render-'+fmt)).mkdir(parents=True,exist_ok=True)


def export_project(data,folder,fmt,ffmpeg,target_path=None,overwrite=False):
    if not Path(ffmpeg).is_file():
        raise RuntimeError('FFmpeg не найден. Укажите ffmpeg.exe кнопкой «FFmpeg».')
    mixer=Mixer(data)
    if mixer.end<=0:
        raise RuntimeError('Нет слышимых клипов для экспорта.')
    reserved=False
    if target_path is None:
        Path(folder).mkdir(parents=True,exist_ok=True)
        base=Path(folder)/f'recording_{datetime.now():%Y-%m-%d_%H-%M-%S}'
        suffix=0
        while True:
            target=Path(str(base)+(f'_{suffix}' if suffix else '')+'.'+fmt)
            try:
                with target.open('xb'):
                    pass
                reserved=True
                break
            except FileExistsError:
                suffix+=1
    else:
        target=Path(target_path)
        if not overwrite or not target.exists():
            with target.open('xb'):
                pass
            reserved=True
    part=target.with_name(target.stem+'.'+uid()+'.partial.'+fmt)
    try:
        with tempfile.TemporaryDirectory(prefix='studio_render_') as temp:
            pcm=Path(temp)/'mix.wav'
            with sf.SoundFile(str(pcm),'w',samplerate=RATE,channels=1,subtype='FLOAT') as out:
                for start in range(0,mixer.end,8192):
                    out.write(mixer.read(start,min(8192,mixer.end-start)))
            codec=['-c:a','libmp3lame','-b:a','192k'] if fmt=='mp3' else ['-c:a','pcm_s24le']
            result=subprocess.run([str(ffmpeg),'-hide_banner','-loglevel','error','-y','-i',str(pcm),*codec,str(part)],
                                  capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode:
                raise RuntimeError(result.stderr.decode('utf-8',errors='replace')[-1600:])
            part.replace(target)
        return str(target)
    except Exception:
        part.unlink(missing_ok=True)
        if reserved:
            target.unlink(missing_ok=True)
        raise
    finally:
        mixer.close()


def clip_project(clip):
    c=copy.deepcopy(clip)
    c['start']=0
    return {'tracks':[{'muted':False,'clips':[c]}]}
