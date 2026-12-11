"""Disk-backed recording and playback. No UI work in PortAudio callbacks."""
import queue
import threading
import time
from pathlib import Path
import numpy as np
import sounddevice as sd
import soundfile as sf


def devices():
    hosts = sd.query_hostapis()
    return [dict(index=i, name=d['name'], host=hosts[d['hostapi']]['name'],
                 channels=d['max_input_channels'], rate=int(d['default_samplerate']))
            for i, d in enumerate(sd.query_devices()) if d['max_input_channels'] > 0]


def identity(d):
    return {k: d[k] for k in ('name', 'host', 'channels')}


def resolve_preferred(items, preferred):
    matches = [d for d in items if identity(d) == preferred]
    return matches[0]['index'] if len(matches) == 1 else None


class Recorder:
    def __init__(self):
        self.stream = None
        self.recording = False
        self.paused = False
        self.level = 0.0
        self.last_callback = 0.0
        self.error = ''
        self.peaks = []
        self.frames = 0
        self.rate = 48000
        self.q = queue.Queue(maxsize=256)
        self.worker = None
        self.path = None

    def monitor(self, device):
        self.close()
        self.error = ''
        for rate in dict.fromkeys((48000, device['rate'], 44100)):
            try:
                sd.check_input_settings(device=device['index'], channels=1, samplerate=rate, dtype='float32')
                self.rate = rate
                break
            except Exception:
                continue
        else:
            raise RuntimeError('Микрофон не поддерживает доступный формат моно.')
        self.stream = sd.InputStream(device=device['index'], channels=1, samplerate=self.rate,
                                     dtype='float32', blocksize=1024, callback=self._callback)
        self.last_callback = time.monotonic()
        self.stream.start()

    def _callback(self, data, frames, timing, status):
        self.last_callback = time.monotonic()
        self.level = float(np.max(np.abs(data)))
        if status:
            self.error = 'Сбой аудиобуфера: ' + str(status)
        if self.recording and not self.paused:
            try:
                self.q.put_nowait(data.copy())
            except queue.Full:
                self.error = 'Переполнение буфера: запись остановлена для защиты от потери звука.'
                self.recording = False

    def start(self, path):
        if self.stream is None:
            raise RuntimeError('Сначала выберите доступный микрофон.')
        self.path = Path(path)
        self.frames = 0
        self.peaks = []
        self.error = ''
        self.paused = False
        self.q = queue.Queue(maxsize=256)
        self.file = sf.SoundFile(str(path), mode='w', samplerate=self.rate, channels=1, subtype='PCM_24')
        self.worker = threading.Thread(target=self._write, daemon=True)
        self.worker.start()
        self.recording = True

    def _write(self):
        try:
            while True:
                data = self.q.get()
                if data is None:
                    break
                self.file.write(data)
                self.frames += len(data)
                self.peaks.append((float(data.min()), float(data.max())))
                if len(self.peaks) % 46 == 0:
                    self.file.flush()
        except Exception as exc:
            self.error = 'Ошибка записи на диск: ' + str(exc)
            self.recording = False
        finally:
            self.file.close()

    def stop(self):
        self.recording = False
        if self.stream:
            try:
                self.stream.stop()  # waits for callback before placing sentinel
            except Exception:
                try:
                    self.stream.abort()
                except Exception:
                    pass
        if self.worker and self.worker.is_alive():
            while self.worker.is_alive():
                try:
                    self.q.put(None, timeout=.1)
                    break
                except queue.Full:
                    pass
            self.worker.join()
        self.worker = None
        if self.stream:
            try:
                self.stream.start()
            except Exception:
                self.stream.close()
                self.stream = None

    def close(self):
        if self.worker:
            self.stop()
        if self.stream:
            self.stream.close()
            self.stream = None


class Player:
    def __init__(self):
        self.thread = None
        self.cancel = threading.Event()
        self.position = 0.0
        self.error = ''

    @property
    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def stop(self):
        self.cancel.set()
        if self.thread:
            self.thread.join(timeout=2)
        self.thread = None

    def play(self, path, start, end):
        self.stop()
        self.cancel.clear()
        self.error = ''
        self.position = start
        def run():
            try:
                with sf.SoundFile(str(path)) as f:
                    f.seek(round(start*f.samplerate))
                    end_frame = min(len(f), round(end*f.samplerate))
                    with sd.OutputStream(samplerate=f.samplerate, channels=f.channels, dtype='float32') as out:
                        while not self.cancel.is_set() and f.tell() < end_frame:
                            data = f.read(min(1024, end_frame-f.tell()), dtype='float32', always_2d=True)
                            if not len(data):
                                break
                            out.write(data)
                            self.position = f.tell()/f.samplerate
            except Exception as exc:
                self.error = str(exc)
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()


def read_peaks(path):
    peaks = []
    with sf.SoundFile(str(path)) as f:
        duration, rate = len(f)/f.samplerate, f.samplerate
        for block in f.blocks(blocksize=1024, dtype='float32'):
            peaks.append((float(block.min()), float(block.max())))
    return peaks, duration, rate
