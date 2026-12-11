"""Synthetic, hardware-independent regression checks. Not a microphone test."""
import sys
import types
import tempfile
import copy
import shutil
from pathlib import Path
fake=types.ModuleType('sounddevice')
sys.modules['sounddevice']=fake
import numpy as np
import soundfile as sf
from project import Project,RATE,Mixer,export_project,peaks_for,clip_project,protect


def run():
 with tempfile.TemporaryDirectory() as td:
  folder=Path(td)
  path=folder/'тест.wav'
  sf.write(path,np.full(RATE*2,.25,dtype='float32'),RATE,subtype='FLOAT')
  p=Project()
  c=dict(id='a',path=str(path),name='A',start=RATE*5,length=RATE,source_frames=RATE*2,rate=RATE)
  c['in']=RATE//2
  p.tracks[0]['clips'].append(c)
  assert not p.fits(0,RATE*5,100)
  assert p.fits(0,RATE*6,100)
  assert not p.edit('a',0,-1,0,RATE)
  assert p.edit('a',1,6*RATE,RATE//2,RATE)
  p.undo();assert p.locate('a')[0]==0
  p.redo();assert p.locate('a')[0]==1
  p.delete('a');assert p.locate('a')[1] is None
  p.undo();assert p.locate('a')[1]['in']==RATE//2
  print('PASS edit, collision rejection, delete, undo/redo')
  b=copy.deepcopy(p.locate('a')[1]);b.update(id='b',start=6*RATE)
  p.tracks[0]['clips'].append(b)
  mixer=Mixer(p.data)
  assert np.allclose(mixer.read(0,RATE),0)
  assert np.allclose(mixer.read(6*RATE,RATE),.5)
  assert np.allclose(mixer.read(7*RATE,1000),0)
  mixer.close()
  p.tracks[0]['muted']=True
  mixer=Mixer(p.data);assert np.allclose(mixer.read(6*RATE,RATE),.25);mixer.close()
  print('PASS initial silence, sum of lanes, mute and end silence')
  # Resampling is stable across render chunk boundaries.
  other=folder/'44k.wav'
  sf.write(other,np.sin(np.arange(44100)*2*np.pi*440/44100)*.3,44100,subtype='FLOAT')
  resampled=copy.deepcopy(c);resampled.update(path=str(other),start=0,length=RATE,source_frames=RATE,rate=44100)
  resampled['in']=0
  mix=Mixer(clip_project(resampled))
  whole=mix.read(0,RATE)
  chunks=np.concatenate([mix.read(i,min(1024,RATE-i)) for i in range(0,RATE,1024)])
  assert np.array_equal(whole,chunks)
  mix.close()
  print('PASS source-rate conversion is independent of render block size')
  assert np.max(np.abs(protect(np.array([-4,-1,0,1,4],dtype='float32'))))<=1
  assert np.allclose(protect(np.array([.25,-.25],dtype='float32')),[.25,-.25])
  print('PASS shared limiter bounds summed output and preserves normal levels')
  values,frames,rate=peaks_for(path)
  values2,frames2,rate2=peaks_for(path)
  assert np.array_equal(values,values2) and frames2==RATE*2
  print('PASS disk peak cache reload')
  ffmpeg=shutil.which('ffmpeg') or (r'C:\ffmpeg\bin\ffmpeg.exe' if Path(r'C:\ffmpeg\bin\ffmpeg.exe').exists() else None)
  if ffmpeg:
   result=export_project(p.data,folder,'wav',ffmpeg)
   output,rate=sf.read(result)
   assert len(output)==7*RATE
   assert np.allclose(output[:6*RATE],0)
   assert np.allclose(output[6*RATE:],.25,atol=2e-6)
   result2=export_project(p.data,folder,'wav',ffmpeg)
   assert result!=result2
   mp3=export_project(clip_project(resampled),folder,'mp3',ffmpeg)
   import subprocess
   decoded=folder/'decoded.wav'
   subprocess.run([ffmpeg,'-v','error','-i',mp3,str(decoded)],check=True)
   assert abs(sf.info(decoded).duration-1)<1/RATE
   print('PASS complete montage WAV export with six seconds leading silence; MP3 clip export; safe filenames')
  else:print('SKIP FFmpeg not found')
  # Migration preserves old trim; deleted source files must not reappear.
  import main
  from main import atomic_json
  main.DATA=folder/'session';main.DATA.mkdir()
  main.TAKES=main.DATA/'takes';main.TAKES.mkdir()
  old=[dict(path=str(path),name='Старый дубль',left=.2,right=1.2,duration=2,rate=RATE)]
  atomic_json(main.DATA/'session.json',old)
  migrated,cache,did_migrate,warnings=main.Window.read_project()
  assert did_migrate and (main.DATA/'session-v1-backup.json').exists()
  old_clip=migrated['tracks'][0]['clips'][0]
  assert old_clip['in']==9600 and old_clip['length']==RATE and old_clip['start']==0
  migrated['tracks'][0]['clips'].clear()
  atomic_json(main.DATA/'project.json',migrated)
  loaded,cache,did_migrate,warnings=main.Window.read_project()
  assert not any(t['clips'] for t in loaded['tracks'])
  print('PASS 1.0 migration backup, trim preserved; deleted clips stay deleted after reload')


if __name__=='__main__':run()
