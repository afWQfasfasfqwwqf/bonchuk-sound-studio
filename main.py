import sys
import os
import json
import time
import uuid
import logging
import copy
import math
import shutil
import subprocess
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Qt, QTimer, QUrl, QObject, Signal, Slot, QLockFile
from PySide6.QtGui import QKeySequence, QShortcut, QDesktopServices
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,
    QPushButton,QComboBox,QCheckBox,QSplitter,QListWidget,QListWidgetItem,QDoubleSpinBox,
    QMessageBox,QProgressBar,QInputDialog,QFileDialog)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage, QWebEngineSettings
from PySide6.QtWebChannel import QWebChannel
from audio import Recorder,Player,devices,identity,resolve_preferred,read_peaks
from project import Project, ProjectPlayer, RATE, new_track, uid, peaks_for, export_project, clip_project, ensure_render_folders
from timeline import Timeline

ROOT=Path(__file__).resolve().parent
APP_NAME='Bonchuk Sound Studio'
APP_DATA_ROOT=Path(os.environ.get('LOCALAPPDATA',Path.home()/'.local/share'))
# Preserve existing projects and absolute audio paths from earlier versions.
LEGACY_DATA=APP_DATA_ROOT/'TeleprompterStudio'
DATA=APP_DATA_ROOT/'BonchukSoundStudio'
if not DATA.exists() and LEGACY_DATA.exists():
    DATA=LEGACY_DATA
DATA.mkdir(parents=True,exist_ok=True)
TAKES=DATA/'takes'
TAKES.mkdir(exist_ok=True)
logging.basicConfig(filename=str(DATA/'studio.log'),level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',encoding='utf-8')
FFMPEG=r'C:\ffmpeg\bin\ffmpeg.exe'
STYLE='''
QWidget {background:#171d25;color:#e9eff4;font-family:"Segoe UI";font-size:12px;}
QMainWindow {background:#0b0e12;}
QPushButton {background:#222a35;border:1px solid #303945;border-radius:8px;padding:8px 12px;}
QPushButton:hover {background:#303b48;border-color:#70ddc2;}
QPushButton:disabled {color:#687587;background:#1a2029;}
QPushButton#primary {background:#70ddc2;color:#08241e;font-weight:700;}
QPushButton#record {background:#d64d60;color:white;font-weight:700;}
QPushButton#record:disabled,QPushButton#primary:disabled {background:#253239;color:#687587;border-color:#303945;}
QComboBox,QDoubleSpinBox,QListWidget {background:#0b0e12;border:1px solid #303945;border-radius:6px;padding:5px;}
QListWidget::item {padding:9px;border-bottom:1px solid #222a35;}
QListWidget::item:selected {background:#25423f;color:#70ddc2;}
QCheckBox {spacing:7px;}
QProgressBar {background:#0b0e12;border:0;border-radius:4px;max-height:12px;}
QProgressBar::chunk {background:#70ddc2;border-radius:4px;}
QSplitter::handle {background:#303945;height:6px;width:6px;}
QLabel#muted {color:#9aa8b8;}
'''


def atomic_json(path,data):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(path)


def export_audio(track, output, fmt, ffmpeg):
    """Reserve final name, encode into sibling partial file and atomically replace."""
    if not Path(ffmpeg).is_file():
        raise RuntimeError('FFmpeg не найден. Укажите ffmpeg.exe кнопкой «FFmpeg».')
    base=output/f'recording_{datetime.now():%Y-%m-%d_%H-%M-%S}'
    n=0
    while True:
        target=Path(str(base)+(f'_{n}' if n else '')+'.'+fmt)
        try:
            with target.open('xb'):
                pass
            break
        except FileExistsError:
            n+=1
    part=target.with_name(target.stem+'.partial.'+fmt)
    codec=['-c:a','libmp3lame','-b:a','192k'] if fmt=='mp3' else ['-c:a','pcm_s24le']
    # Sample boundaries are evaluated in the original sample rate.
    a,b=round(track['left']*track['rate']),round(track['right']*track['rate'])
    args=[str(ffmpeg),'-hide_banner','-loglevel','error','-y','-i',track['path'],
          '-af',f'atrim=start_sample={a}:end_sample={b},asetpts=PTS-STARTPTS',*codec,str(part)]
    try:
        result=subprocess.run(args,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:
            raise RuntimeError(result.stderr.decode('utf-8',errors='replace')[-1800:])
        part.replace(target)
        return str(target)
    except Exception:
        part.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise


class Bridge(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
    @Slot(str)
    def saveState(self,text):
        try:
            atomic_json(DATA/'script.json',json.loads(text))
        except Exception:
            logging.exception('Save scenario')
    @Slot()
    def stopRecording(self):
        self.window.stop_recording()
    @Slot()
    def record(self):
        self.window.start_recording()
    @Slot()
    def saveAudio(self):
        self.window.save_audio()
    @Slot(bool)
    def clean(self,on):
        self.window.header.setVisible(not on)
        self.window.audio_panel.setVisible(not on)
    @Slot()
    def fullscreen(self):
        self.window.showNormal() if self.window.isFullScreen() else self.window.showFullScreen()
    @Slot(str)
    def saveText(self,text):
        name,_=QFileDialog.getSaveFileName(self.window,'Сохранить сценарий',str(ROOT/'scenario.txt'),'Текст (*.txt)')
        if name:
            try:
                Path(name).write_text(text,encoding='utf-8')
            except Exception as exc:
                self.window.error(str(exc))


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1380,900)
        self.setMinimumSize(1050,680)
        try:
            self.cfg=json.loads((DATA/'settings.json').read_text(encoding='utf-8'))
        except Exception:
            self.cfg={}
        self.rec=Recorder()
        self.player=ProjectPlayer()
        self.project=Project()
        self.pool=ThreadPoolExecutor(max_workers=2)
        self.jobs=[]
        self.record_clip=None
        self.record_track=None
        self.countdown=-1
        self.last_export=None
        self.was_playing=False
        self.clip_play_origin=0
        self.loading=True
        self.export_revision=None
        self.dirty=False
        self.device_items=[]
        self.exporting=False
        self.suppress=False
        self.last_error=''
        self.was_playing=False
        self.linked_recording=False
        self.build()
        self.refresh_devices()
        self.restore_project()
        size=self.cfg.get('size',[1380,980])
        available=QApplication.primaryScreen().availableGeometry()
        self.resize(min(size[0],available.width()-20),min(size[1],available.height()-40))
        self.split.setSizes(self.cfg.get('split',[470,420]))
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(70)
        self.autosave=QTimer(self)
        self.autosave.timeout.connect(self.persist)
        self.autosave.start(3000)
        for key,fn in [('Ctrl+R',self.start_recording),('Ctrl+S',self.save_audio)]:
            shortcut=QShortcut(QKeySequence(key),self)
            shortcut.activated.connect(fn)
        QShortcut(QKeySequence('Escape'),self).activated.connect(self.exit_clean)
        self.statusBar().showMessage('Выберите микрофон. Запись сохраняется локально.')
        try:
            ensure_render_folders(ROOT)
        except OSError:
            logging.exception('Create render folders')
            self.statusBar().showMessage('Не удалось создать папки экспорта. Используйте «Сохранить как» или переместите программу в доступную папку.')

    def exit_clean(self):
        self.js("if(app.classList.contains('clean')) clean();")
        if self.isFullScreen():
            self.showNormal()

    def button(self,text,fn,layout,kind=None):
        b=QPushButton(text)
        if kind:
            b.setObjectName(kind)
        b.clicked.connect(fn)
        layout.addWidget(b)
        return b

    def build(self):
        central=QWidget()
        self.setCentralWidget(central)
        outer=QVBoxLayout(central)
        outer.setContentsMargins(0,0,0,0)
        outer.setSpacing(0)
        self.header=QWidget()
        hv=QVBoxLayout(self.header)
        hv.setContentsMargins(14,10,14,10)
        h=QHBoxLayout()
        hv.addLayout(h)
        brand=QLabel('●  '+APP_NAME)
        brand.setStyleSheet('font-size:16px;font-weight:700;color:#70ddc2;')
        h.addWidget(brand)
        h.addSpacing(15)
        h.addWidget(QLabel('Микрофон'))
        self.mic=QComboBox()
        self.mic.setMinimumWidth(270)
        h.addWidget(self.mic,1)
        self.refresh_btn=self.button('Обновить',self.refresh_devices,h)
        self.button('FFmpeg',self.choose_ffmpeg,h)
        self.button('Дорожки ▾',lambda:self.audio_panel.setVisible(not self.audio_panel.isVisible()),h)
        self.mic.currentIndexChanged.connect(self.device_changed)
        row=QHBoxLayout()
        hv.addLayout(row)
        self.preferred=QCheckBox('Запомнить этот микрофон как приоритетный')
        self.preferred.clicked.connect(self.set_preferred)
        row.addWidget(self.preferred)
        self.forget=self.button('Снять приоритет',self.forget_preferred,row)
        self.level=QProgressBar()
        self.level.setRange(0,600)
        self.level.setTextVisible(False)
        self.level.setMinimumWidth(90)
        row.addWidget(self.level,1)
        self.db=QLabel('−∞ dBFS')
        self.db.setMinimumWidth(110)
        row.addWidget(self.db)
        self.device_status=QLabel('')
        self.device_status.setObjectName('muted')
        hv.addWidget(self.device_status)
        outer.addWidget(self.header)
        self.split=QSplitter(Qt.Vertical)
        outer.addWidget(self.split,1)
        self.web=QWebEngineView()
        self.profile=QWebEngineProfile('BonchukSoundStudio',self)
        self.profile.setPersistentStoragePath(str(DATA/'web'))
        self.page=QWebEnginePage(self.profile,self.web)
        self.web.setPage(self.page)
        self.page.settings().setAttribute(QWebEngineSettings.FullScreenSupportEnabled,True)
        self.page.fullScreenRequested.connect(self.fullscreen_request)
        self.bridge=Bridge(self)
        self.channel=QWebChannel(self.page)
        self.channel.registerObject('studio',self.bridge)
        self.page.setWebChannel(self.channel)
        self.web.load(QUrl.fromLocalFile(str(ROOT/'teleprompter.html')))
        self.web.loadFinished.connect(self.loaded)
        self.split.addWidget(self.web)
        self.audio_panel=QWidget()
        av=QVBoxLayout(self.audio_panel)
        av.setContentsMargins(14,8,14,8)
        av.setSpacing(8)
        transport=QHBoxLayout()
        av.addLayout(transport)
        self.record_btn=self.button('● Запись',self.start_recording,transport,'record')
        self.pause_btn=self.button('Ⅱ Пауза',self.pause_recording,transport)
        self.stop_btn=self.button('■ Стоп',self.stop_recording,transport)
        self.play_btn=self.button('▶ Прослушать',self.play,transport)
        self.time_label=QLabel('00:00.0')
        self.time_label.setStyleSheet('font-size:18px;font-weight:700;')
        transport.addWidget(self.time_label)
        transport.addStretch()
        self.format=QComboBox()
        self.format.addItems(['MP3 · 192 kbps','WAV · 24-bit'])
        self.format.setCurrentIndex(self.cfg.get('format',0))
        transport.addWidget(self.format)
        self.save_btn=self.button('Быстрое сохранение',self.save_audio,transport,'primary')
        self.save_as_btn=self.button('Сохранить как',self.save_as,transport)
        self.folder_btn=self.button('Открыть папку',self.open_folder,transport)
        options=QHBoxLayout()
        av.addLayout(options)
        self.linked=QCheckBox('Запускать суфлёр вместе с записью')
        self.linked.setChecked(self.cfg.get('linked',True))
        options.addWidget(self.linked)
        options.addWidget(QLabel('Отсчёт'))
        self.delay=QComboBox()
        self.delay.addItems(['0 с','3 с','5 с'])
        self.delay.setCurrentIndex(self.cfg.get('delay',1))
        options.addWidget(self.delay)
        options.addStretch()
        hint=QLabel('Ctrl + колесо: масштаб · Shift + колесо: время · Delete: удалить клип')
        hint.setObjectName('muted')
        options.addWidget(hint)
        self.timeline=Timeline(self.project)
        self.timeline.changed.connect(self.project_changed)
        self.timeline.selected.connect(self.selection_changed)
        self.timeline.seek.connect(self.seek)
        self.timeline.deleteRequested.connect(self.delete_clip)
        self.timeline.undoRequested.connect(self.undo)
        self.timeline.redoRequested.connect(self.redo)
        self.timeline.playRequested.connect(self.play)
        self.timeline.clipPlayRequested.connect(self.play_clip)
        self.timeline.clipSaveRequested.connect(self.save_clip)
        self.timeline.renameRequested.connect(self.rename_clip)
        self.timeline.notice.connect(lambda text:self.statusBar().showMessage(text,6000))
        av.addWidget(self.timeline,1)
        trimrow=QHBoxLayout()
        av.addLayout(trimrow)
        self.add_btn=self.button('+ Дорожка',self.add_track,trimrow)
        self.rename_btn=self.button('Имя клипа',self.rename_clip,trimrow)
        self.delete_btn=self.button('Удалить',self.delete_clip,trimrow)
        self.selection_label=QLabel('Кликните по дорожке, затем нажмите «Запись»')
        self.selection_label.setObjectName('muted')
        trimrow.addWidget(self.selection_label,1)
        self.undo_btn=self.button('↶',self.undo,trimrow)
        self.redo_btn=self.button('↷',self.redo,trimrow)
        self.button('В начало',self.go_start,trimrow)
        self.button('Показать целиком',self.timeline.fit,trimrow)
        self.split.addWidget(self.audio_panel)
        self.split.setStretchFactor(0,3)
        self.split.setStretchFactor(1,2)
        self.update_buttons()

    def loaded(self,ok):
        if not ok:
            self.error('Не удалось загрузить локальный суфлёр.')
            return
        try:
            state=json.loads((DATA/'script.json').read_text(encoding='utf-8'))
            self.js('window.restoreStudio('+json.dumps(state,ensure_ascii=False)+');')
        except FileNotFoundError:
            pass
        except Exception:
            logging.exception('Restore scenario')

    def js(self,code):
        self.page.runJavaScript(code)

    def fullscreen_request(self,request):
        request.accept()
        self.showFullScreen() if request.toggleOn() else self.showNormal()

    def choose_ffmpeg(self):
        filename,_=QFileDialog.getOpenFileName(self,'Укажите ffmpeg.exe',self.cfg.get('ffmpeg',FFMPEG),'FFmpeg (ffmpeg.exe);;Все файлы (*)')
        if filename:
            self.cfg['ffmpeg']=filename
            self.persist()

    def error(self,message):
        logging.error(message)
        QMessageBox.warning(self,APP_NAME,message)

    def refresh_devices(self):
        if self.record_clip or self.countdown>=0:
            return
        self.mic.blockSignals(True)
        self.mic.clear()
        self.mic.addItem('— Выберите микрофон —',None)
        try:
            self.device_items=devices()
            for d in self.device_items:
                self.mic.addItem(f"{d['name']} · {d['host']} · №{d['index']}",d)
        except Exception as exc:
            self.device_items=[]
            self.device_status.setText('Аудиоустройства недоступны: '+str(exc))
        preferred=self.cfg.get('preferred')
        idx=resolve_preferred(self.device_items,preferred) if preferred else None
        if idx is not None:
            for i in range(1,self.mic.count()):
                if self.mic.itemData(i)['index']==idx:
                    self.mic.setCurrentIndex(i)
                    break
        self.mic.blockSignals(False)
        self.device_changed()
        if preferred and idx is None:
            self.device_status.setText('Приоритетный микрофон не найден или неоднозначен. Выберите устройство явно.')

    def device_changed(self,*args):
        d=self.mic.currentData()
        self.preferred.setChecked(bool(d and identity(d)==self.cfg.get('preferred')))
        try:
            self.rec.close()
            if d:
                self.rec.monitor(d)
                self.device_status.setText(f"Вход: {d['name']} · {self.rec.rate} Гц · моно")
            else:
                self.device_status.setText('Выберите микрофон для записи.')
        except Exception as exc:
            logging.exception('Microphone')
            self.rec.close()
            self.device_status.setText('Не удалось открыть микрофон: '+str(exc))
        self.update_buttons()

    def set_preferred(self,checked):
        d=self.mic.currentData()
        if checked and d:
            self.cfg['preferred']=identity(d)
        elif d and identity(d)==self.cfg.get('preferred'):
            self.cfg.pop('preferred',None)
        self.preferred.setChecked(bool(d and identity(d)==self.cfg.get('preferred')))
        self.persist()

    def forget_preferred(self):
        self.cfg.pop('preferred',None)
        self.preferred.setChecked(False)
        self.persist()

    def update_buttons(self):
        busy=self.record_clip is not None or self.countdown>=0
        locked=busy or self.exporting or self.loading
        selected=self.project.locate(self.timeline.clip_id)[1] is not None
        self.record_btn.setEnabled(not locked and self.rec.stream is not None)
        self.stop_btn.setEnabled(busy or self.player.active)
        self.pause_btn.setEnabled(self.record_clip is not None)
        for w in (self.mic,self.refresh_btn,self.preferred,self.forget,self.linked,self.delay):
            w.setEnabled(not busy)
        for w in (self.rename_btn,self.delete_btn):
            w.setEnabled(selected and not locked)
        self.play_btn.setEnabled(not locked and self.project.end()>0)
        self.save_btn.setEnabled(not locked and self.project.end()>0)
        self.save_as_btn.setEnabled(not locked and self.project.end()>0)
        self.add_btn.setEnabled(not locked)
        self.undo_btn.setEnabled(not locked and bool(self.project.undo_stack))
        self.redo_btn.setEnabled(not locked and bool(self.project.redo_stack))
        self.timeline.locked=locked

    def project_changed(self):
        self.player.stop()
        self.was_playing=False
        self.dirty=True
        self.timeline.refresh()
        self.selection_changed(self.timeline.clip_id)
        self.persist()

    def selection_changed(self,clip_id):
        _,c=self.project.locate(clip_id)
        if c:
            self.selection_label.setText(f"Начало {c['start']/RATE:.3f} с  ·  Длина {c['length']/RATE:.3f} с")
        else:
            self.selection_label.setText(f"Запись: дорожка {self.timeline.active_track+1} · {self.project.data['cursor']/RATE:.3f} с")
        self.update_buttons()

    def add_track(self):
        if self.timeline.locked:return
        self.project.checkpoint()
        self.project.tracks.append(new_track(f'Дорожка {len(self.project.tracks)+1}'))
        self.timeline.active_track=len(self.project.tracks)-1
        self.project_changed()
        self.timeline.ensure_row(self.timeline.active_track)

    def start_recording(self):
        if self.timeline.locked or self.rec.stream is None:return
        self.player.stop()
        self.record_start=int(self.project.data['cursor'])
        self.requested_track=self.timeline.active_track
        self.countdown=[0,3,5][self.delay.currentIndex()]
        self.count_deadline=time.monotonic()+self.countdown
        self.linked_recording=self.linked.isChecked()
        if self.linked_recording:self.js('stop();')
        self.update_buttons()
        if self.countdown==0:self.begin_recording()

    def begin_recording(self):
        self.countdown=-1
        path=TAKES/(uid()+'.wav')
        try:
            self.rec.start(path)
        except Exception as exc:
            self.error('Не удалось начать запись: '+str(exc))
            self.update_buttons();return
        self.project.checkpoint()
        target=self.project.safe_track(self.requested_track,self.record_start,1)
        c=dict(id=uid(),path=str(path),name=f'Запись {datetime.now():%H:%M:%S}',start=self.record_start,
               length=1,source_frames=1,rate=self.rec.rate,in_progress=True)
        c['in']=0
        self.project.tracks[target]['clips'].append(c)
        self.record_clip=c
        self.record_track=target
        self.timeline.active_track=target
        self.timeline.clip_id=c['id']
        self.timeline.peaks[str(path)]=(self.rec.peaks,self.rec.rate)
        self.dirty=True
        self.timeline.refresh();self.timeline.ensure_row(target)
        self.persist()
        if target!=self.requested_track:
            self.statusBar().showMessage('Место занято: запись размещена на свободной дорожке с тем же временем начала.',7000)
        if self.linked_recording:self.js('if(!playing) start();')
        self.pause_btn.setText('Ⅱ Пауза');self.update_buttons()

    def pause_recording(self):
        if self.record_clip:
            self.rec.paused=not self.rec.paused
            self.pause_btn.setText('▶ Продолжить' if self.rec.paused else 'Ⅱ Пауза')
            if self.linked_recording:self.js('stop();' if self.rec.paused else 'if(!playing) start();')

    def grow_recording(self):
        if not self.record_clip:return
        c=self.record_clip
        frames=max(1,round(self.rec.frames/self.rec.rate*RATE))
        target=self.project.safe_track(self.record_track,c['start'],frames,c['id'])
        if target!=self.record_track:
            self.project.tracks[self.record_track]['clips'].remove(c)
            self.project.tracks[target]['clips'].append(c)
            self.record_track=target
            self.timeline.active_track=target
            self.timeline.refresh();self.timeline.ensure_row(target)
            self.statusBar().showMessage('Запись пересекла другой клип и перенесена на свободную дорожку. Исходные клипы сохранены.',8000)
        c['length']=frames;c['source_frames']=frames
        self.project.data['cursor']=c['start']+frames

    def stop_recording(self):
        self.player.stop()
        self.countdown=-1
        if self.record_clip:
            c=self.record_clip
            try:self.rec.stop()
            except Exception as exc:
                logging.exception('Stop input')
                self.statusBar().showMessage('Ошибка устройства: '+str(exc))
            self.grow_recording()
            c['in_progress']=False
            if self.rec.frames==0:
                self.project.tracks[self.record_track]['clips'].remove(c)
                self.timeline.clip_id=None
            else:
                self.jobs.append(('peaks',self.pool.submit(peaks_for,c['path']),c['path']))
            self.record_clip=None;self.record_track=None
            self.persist()
        if self.linked_recording:self.js('stop();')
        self.js("window.setRecording(false,'');")
        self.pause_btn.setText('Ⅱ Пауза')
        self.time_label.setText(self.time_string(self.project.data['cursor']))
        self.timeline.refresh();self.selection_changed(self.timeline.clip_id)
        self.update_buttons()

    def seek(self,frame):
        if self.record_clip:return
        self.player.stop()
        self.was_playing=False
        self.project.data['cursor']=frame
        self.time_label.setText(self.time_string(frame))
        self.timeline.refresh()
        self.update_buttons()

    def go_start(self):
        if self.timeline.locked:return
        self.seek(0)
        self.timeline.horizontalScrollBar().setValue(0)
        self.timeline.refresh()

    def play(self):
        if self.timeline.locked:return
        if self.player.active:
            self.player.stop()
            self.project.data['cursor']=self.player.position+self.clip_play_origin
            self.was_playing=False
        else:
            if self.project.data['cursor']>=self.project.end():self.project.data['cursor']=0
            self.clip_play_origin=0
            self.player.play(self.project.data,self.project.data['cursor'])
            self.was_playing=True
        self.timeline.setFocus();self.update_buttons()

    def play_clip(self):
        _,c=self.project.locate(self.timeline.clip_id)
        if c and not self.timeline.locked:
            self.clip_play_origin=c['start']
            self.player.play(clip_project(c),0)
            self.was_playing=True
            self.update_buttons()

    def delete_clip(self):
        if self.timeline.locked:return
        self.player.stop();self.was_playing=False
        if self.project.delete(self.timeline.clip_id):
            self.timeline.clip_id=None
            self.project_changed()
            self.statusBar().showMessage('Клип удалён из монтажа. Ctrl+Z — вернуть.',4000)

    def rename_clip(self):
        if self.timeline.locked:return
        _,c=self.project.locate(self.timeline.clip_id)
        if c:
            name,ok=QInputDialog.getText(self,'Имя клипа','Название',text=c['name'])
            if ok and name.strip():
                self.project.checkpoint();c['name']=name.strip();self.project_changed()

    def undo(self):
        if not self.timeline.locked and self.project.undo():self.project_changed()

    def redo(self):
        if not self.timeline.locked and self.project.redo():self.project_changed()

    def save_audio(self):
        self.begin_export(False)

    def save_clip(self):
        self.begin_export(True)

    def save_as(self):
        if self.timeline.locked or self.project.end()<=0:return
        fmt='mp3' if self.format.currentIndex()==0 else 'wav'
        filters={'mp3':'MP3 (*.mp3)','wav':'WAV (*.wav)'}
        initial=ROOT/('render-'+fmt)/f'recording_{datetime.now():%Y-%m-%d_%H-%M-%S}.{fmt}'
        name,selected_filter=QFileDialog.getSaveFileName(
            self,'Сохранить как',str(initial),'MP3 (*.mp3);;WAV (*.wav)',filters[fmt],
            QFileDialog.DontConfirmOverwrite)
        if not name:return
        fmt='wav' if selected_filter==filters['wav'] else 'mp3'
        target=Path(name)
        # The format selector determines encoding and the extension consistently.
        if target.suffix.lower() not in ('.wav','.mp3'):
            target=Path(str(target)+'.'+fmt)
        else:
            target=target.with_suffix('.'+fmt)
        overwrite=target.exists()
        if overwrite and QMessageBox.question(self,'Заменить файл?',
                f'Файл уже существует:\n{target}\n\nЗаменить его?',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        self.begin_export(False,target,fmt,overwrite)

    def begin_export(self,only_clip,target_path=None,selected_format=None,overwrite=False):
        if self.timeline.locked:return
        _,c=self.project.locate(self.timeline.clip_id)
        if only_clip and not c:return
        snapshot=clip_project(c) if only_clip else copy.deepcopy(self.project.data)
        fmt=selected_format or ('mp3' if self.format.currentIndex()==0 else 'wav')
        folder=Path(target_path).parent if target_path else ROOT/('render-'+fmt)
        if target_path is None:
            try:
                ensure_render_folders(ROOT)
            except OSError as exc:
                self.error('Не удалось создать папки экспорта. Выберите другую папку через «Сохранить как».\n'+str(exc))
                return
        self.exporting=True
        self.export_revision=self.project.revision
        self.jobs.append(('export',self.pool.submit(export_project,snapshot,folder,fmt,self.cfg.get('ffmpeg',FFMPEG),target_path,overwrite),only_clip))
        self.statusBar().showMessage('Сохранение выделенного клипа…' if only_clip else 'Сохранение монтажа…')
        self.save_btn.setText('Сохранение…');self.update_buttons()

    def open_folder(self):
        if self.last_export and sys.platform=='win32':
            subprocess.Popen(['explorer.exe','/select,',str(Path(self.last_export))])
        else:QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT)))

    def persist(self):
        self.cfg.update(size=[self.width(),self.height()],split=self.split.sizes(),format=self.format.currentIndex(),
                        linked=self.linked.isChecked(),delay=self.delay.currentIndex())
        try:
            atomic_json(DATA/'settings.json',self.cfg)
            if not self.loading:
                self.project.data['dirty']=self.dirty
                atomic_json(DATA/'project.json',self.project.data)
        except Exception:
            logging.exception('Persist project')
            self.statusBar().showMessage('Не удалось сохранить проект. Подробности в studio.log.')

    def restore_project(self):
        self.loading=True
        self.statusBar().showMessage('Загрузка проекта и волн…')
        self.jobs.append(('load',self.pool.submit(self.read_project),None))

    @staticmethod
    def read_project():
        project_path=DATA/'project.json'
        migrated=False
        if project_path.exists():
            data=json.loads(project_path.read_text(encoding='utf-8'))
            if data.get('version')!=2:raise RuntimeError('Неизвестная версия проекта. Исходный файл оставлен без изменений.')
        else:
            data=Project().data
            old=DATA/'session.json'
            if old.exists():
                backup=DATA/'session-v1-backup.json'
                if not backup.exists():shutil.copy2(old,backup)
                old_tracks=json.loads(old.read_text(encoding='utf-8'))
                for i,t in enumerate(old_tracks):
                    path=t['path']
                    if not Path(path).exists():continue
                    peaks,frames,rate=peaks_for(path)
                    duration=round(frames/rate*RATE)
                    left=min(max(0,round(t.get('left',0)*RATE)),max(0,duration-1))
                    right=duration if t.get('in_progress') else min(duration,round(t.get('right',duration/RATE)*RATE))
                    if right<=left:continue
                    while i>=len(data['tracks']):data['tracks'].append(new_track(f'Дорожка {i+1}'))
                    # Old standalone trim exports from zero, preserve that audible result.
                    c=dict(id=uid(),path=path,name=t.get('name',f'Дубль {i+1}'),start=0,length=right-left,source_frames=duration,rate=rate,in_progress=False)
                    c['in']=left;data['tracks'][i]['clips'].append(c)
                migrated=True
            else:
                for path in TAKES.glob('*.wav'):
                    peaks,frames,rate=peaks_for(path)
                    if frames==0:continue
                    ti=next((i for i,t in enumerate(data['tracks']) if not t['clips']),None)
                    if ti is None:
                        data['tracks'].append(new_track(f'Дорожка {len(data["tracks"])+1}'));ti=len(data['tracks'])-1
                    c=dict(id=uid(),path=str(path),name='Восстановленная запись',start=0,length=round(frames/rate*RATE),source_frames=round(frames/rate*RATE),rate=rate,in_progress=False)
                    c['in']=0;data['tracks'][ti]['clips'].append(c)
        # Never rediscover intentionally deleted sources when project.json exists.
        cache={};warnings=[]
        for track in data['tracks']:
            for c in track['clips']:
                try:
                    if c['path'] not in cache:
                        values,frames,rate=peaks_for(c['path'])
                        cache[c['path']]=(values,rate,frames)
                    values,rate,frames=cache[c['path']]
                    source_frames=round(frames/rate*RATE)
                    c['source_frames']=source_frames
                    if c.get('in_progress'):
                        c['length']=max(0,source_frames-c['in'])
                        c['in_progress']=False
                    c['length']=max(0,min(c['length'],source_frames-c['in']))
                    c['rate']=rate
                except Exception as exc:
                    warnings.append(f"{c['name']}: {exc}")
        # A recovered growing recording can now meet a later clip: preserve both on separate lanes.
        p=Project(data)
        for ti,track in list(enumerate(p.tracks)):
            for c in list(track['clips']):
                if not p.fits(ti,c['start'],max(1,c['length']),c['id']):
                    target=p.safe_track(ti,c['start'],max(1,c['length']),c['id'])
                    if target!=ti:track['clips'].remove(c);p.tracks[target]['clips'].append(c)
        return data,cache,migrated,warnings

    @staticmethod
    def time_string(frame):
        seconds=frame/RATE
        return f'{int(seconds//60):02}:{seconds%60:04.1f}'

    def tick(self):
        now=time.monotonic()
        level=self.rec.level if self.rec.stream else 0
        db=20*math.log10(max(1e-6,level))
        self.level.setValue(int(max(0,min(600,(db+60)*10))))
        color='#ff6875' if level>=.98 else '#ffd08c' if db>-9 else '#70ddc2'
        self.level.setStyleSheet(f'QProgressBar::chunk {{background:{color};}}')
        self.db.setText(('ПЕРЕГРУЗКА ' if level>=.98 else '')+f'{db:.0f} dBFS')
        if self.countdown>=0:
            remaining=math.ceil(self.count_deadline-now)
            self.time_label.setText(f'Старт через {max(0,remaining)}')
            self.js(f"window.setRecording(true,'Старт через {max(0,remaining)}');")
            if remaining<=0:self.begin_recording()
        if self.record_clip:
            self.grow_recording()
            self.timeline.refresh();self.timeline.follow()
            self.time_label.setText(self.time_string(self.project.data['cursor']))
            self.js('window.setRecording(true,'+json.dumps(('Ⅱ Пауза · ' if self.rec.paused else '● Запись · ')+self.time_label.text())+');')
            if now-self.rec.last_callback>3:self.rec.error='Микрофон перестал передавать звук. Проверьте подключение.'
            if self.rec.error:
                message=self.rec.error;self.stop_recording();self.rec.error='';self.error(message)
        if self.player.active or self.was_playing:
            self.project.data['cursor']=self.player.position+self.clip_play_origin
            self.time_label.setText(self.time_string(self.project.data['cursor']))
            self.timeline.refresh();self.timeline.follow()
        if self.was_playing and not self.player.active:self.update_buttons()
        self.was_playing=self.player.active
        self.play_btn.setText('Ⅱ Прослушивание' if self.player.active else '▶ Прослушать')
        if self.player.error:
            message=self.player.error;self.player.error='';self.error('Не удалось воспроизвести звук: '+message)
        for job in list(self.jobs):
            kind,future,payload=job
            if not future.done():continue
            self.jobs.remove(job)
            try:
                result=future.result()
                if kind=='export':
                    self.last_export=result
                    if not payload and self.export_revision==self.project.revision:self.dirty=False
                    self.statusBar().showMessage('Сохранено: '+result)
                    self.persist()
                elif kind=='peaks':
                    values,frames,rate=result
                    self.timeline.peaks[payload]=(values,rate)
                    self.timeline.refresh()
                elif kind=='load':
                    data,cache,migrated,warnings=result
                    self.project.data=data
                    self.dirty=data.get('dirty',False) or migrated
                    self.timeline.peaks={path:(values,rate) for path,(values,rate,frames) in cache.items()}
                    self.loading=False
                    scroll=data.get('scroll',0)
                    self.timeline.refresh();self.timeline.horizontalScrollBar().setValue(scroll)
                    self.update_buttons();self.persist()
                    self.statusBar().showMessage('Дубли версии 1.0 перенесены. Резервная копия session-v1-backup.json сохранена.' if migrated else 'Кликните на дорожку и время, затем нажмите «Запись».')
                    if warnings:self.error('Часть исходных файлов недоступна:\n'+'\n'.join(warnings[:8]))
            except Exception as exc:
                logging.exception('Background operation')
                if kind=='load':
                    # Keep load lock, do not overwrite an unreadable project with an empty one.
                    self.statusBar().showMessage('Проект не загружен. Исходный файл сохранён. Подробности в studio.log.')
                self.error('Ошибка: '+str(exc))
            finally:
                if kind=='export':
                    self.exporting=False;self.save_btn.setText('Быстрое сохранение');self.update_buttons()

    def closeEvent(self,event):
        if self.exporting:
            self.statusBar().showMessage('Дождитесь окончания сохранения.');event.ignore();return
        if self.record_clip or self.countdown>=0:self.stop_recording()
        if self.dirty and self.project.end(False)>0:
            box=QMessageBox(self)
            box.setWindowTitle('Сохранить монтаж?')
            box.setText('Есть изменения после последнего экспорта. Проект и исходники автоматически сохраняются для следующего запуска.')
            save=box.addButton('Экспортировать',QMessageBox.AcceptRole)
            leave=box.addButton('Выйти без экспорта',QMessageBox.DestructiveRole)
            box.addButton('Отмена',QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton()==save:self.save_audio();event.ignore();return
            if box.clickedButton()!=leave:event.ignore();return
        self.persist();self.player.stop();self.rec.close()
        self.pool.shutdown(wait=True)
        self.timer.stop();self.autosave.stop()
        event.accept()


def main():
    app=QApplication(sys.argv)
    lock=QLockFile(str(DATA/'studio.lock'))
    if not lock.tryLock(0):
        QMessageBox.information(None,APP_NAME,'Приложение уже запущено.')
        return
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    window=Window()
    window.show()
    sys.exit(app.exec())

if __name__=='__main__':
    main()
