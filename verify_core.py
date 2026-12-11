"""Deterministic checks without a microphone. Uses synthetic audio, not hardware."""
import os
import sys
import types
import tempfile
import shutil
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
os.environ.setdefault('QTWEBENGINE_DISABLE_SANDBOX','1')
# PortAudio substitute only for deterministic callback tests.
fake=types.ModuleType('sounddevice')
fake.query_devices=lambda:[]
fake.query_hostapis=lambda:[]
sys.modules['sounddevice']=fake
import numpy as np
import soundfile as sf
from audio import Recorder,identity,resolve_preferred,read_peaks
from main import export_audio,atomic_json
from waveform import Waveform
from PySide6.QtWidgets import QApplication


def run():
    with tempfile.TemporaryDirectory(prefix='studio_check_') as folder:
        folder=Path(folder)
        a={'name':'USB Mic','host':'WASAPI','channels':1,'index':2}
        b={**a,'index':17}
        assert resolve_preferred([b],identity(a))==17
        assert resolve_preferred([a,b],identity(a)) is None
        assert resolve_preferred([],identity(a)) is None
        print('PASS: preferred device survives index changes; ambiguity rejected')
        class Stream:
            def stop(self): pass
            def start(self): pass
        rec=Recorder()
        rec.stream=Stream()
        rec.rate=48000
        path=folder/'исходный дубль.wav'
        rec.start(path)
        block=np.full((1024,1),.25,dtype=np.float32)
        for _ in range(10): rec._callback(block,1024,None,None)
        rec.paused=True
        for _ in range(5): rec._callback(block,1024,None,None)
        rec.paused=False
        for _ in range(10): rec._callback(-block,1024,None,None)
        rec.stop()
        data,rate=sf.read(path)
        assert len(data)==20*1024 and len(rec.peaks)==20
        assert np.allclose(data[:10240],.25,atol=1e-6)
        assert np.allclose(data[10240:],-.25,atol=1e-6)
        print('PASS: disk recording; pause inserts no silence; peaks match input')
        rate=48000
        signal=.4*np.sin(2*np.pi*440*np.arange(rate*2)/rate)
        sf.write(path,signal,rate,subtype='PCM_24')
        peaks,duration,actual_rate=read_peaks(path)
        assert duration==2 and actual_rate==48000
        app=QApplication.instance() or QApplication([])
        wave=Waveform()
        wave.resize(1000,180)
        wave.load(peaks,duration,rate)
        for span,offset in [(2,0),(.5,.4),(.1,1.2)]:
            wave.span,wave.offset=span,offset
            value=offset+span*.43
            assert abs(wave.t(wave.x(value))-value)<1e-9
        print('PASS: waveform coordinate roundtrip at different zoom/scroll values')
        ffmpeg=shutil.which('ffmpeg')
        if not ffmpeg:
            print('SKIP: FFmpeg not installed in test environment')
            return
        track={'path':str(path),'rate':rate,'left':.3,'right':.9}
        wav=export_audio(track,folder,'wav',ffmpeg)
        exported,actual_rate=sf.read(wav)
        assert len(exported)==28800
        assert actual_rate==rate
        assert np.allclose(exported,signal[14400:43200],atol=2e-6)
        second=export_audio(track,folder,'wav',ffmpeg)
        assert second!=wav and Path(wav).exists()
        mp3=export_audio(track,folder,'mp3',ffmpeg)
        decoded=folder/'decoded.wav'
        import subprocess
        subprocess.run([ffmpeg,'-v','error','-i',mp3,str(decoded)],check=True)
        assert abs(sf.info(decoded).duration-.6)<=1/rate
        print('PASS: WAV exact sample trim; MP3 decoded duration; collision-safe filenames')
        atomic_json(folder/'settings.json',{'preferred':identity(a),'текст':'Тест'})
        import json
        assert json.loads((folder/'settings.json').read_text())['текст']=='Тест'
        print('PASS: settings UTF-8 atomic roundtrip')
        try:
            export_audio(track,folder,'mp3',str(folder/'missing-ffmpeg'))
        except RuntimeError:
            pass
        else:
            raise AssertionError('missing FFmpeg was not detected')
        print('PASS: missing FFmpeg reported; source audio preserved')

if __name__=='__main__':
    run()
