import math
from PySide6.QtCore import Qt,Signal,QRectF,QPointF
from PySide6.QtGui import QPainter,QPen,QColor,QPolygonF,QKeySequence
from PySide6.QtWidgets import QAbstractScrollArea,QMenu,QApplication
from project import RATE


class Timeline(QAbstractScrollArea):
    changed=Signal()
    selected=Signal(object)
    seek=Signal(int)
    deleteRequested=Signal()
    undoRequested=Signal()
    redoRequested=Signal()
    playRequested=Signal()
    clipPlayRequested=Signal()
    clipSaveRequested=Signal()
    renameRequested=Signal()
    notice=Signal(str)
    HEADER=172
    RULER=32
    ROW=80

    def __init__(self,project):
        super().__init__()
        self.project=project
        self.peaks={}
        self.clip_id=None
        self.active_track=0
        self.locked=False
        self.press=None
        self.preview=None
        self.dragging=False
        self.setMinimumHeight(292)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.horizontalScrollBar().valueChanged.connect(self.scroll_changed)
        self.verticalScrollBar().valueChanged.connect(lambda _:self.viewport().update())
        self.refresh()

    @property
    def zoom(self):
        return self.project.data.get('zoom',70.)

    def scroll_changed(self,value):
        self.project.data['scroll']=value
        self.viewport().update()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.refresh()

    def refresh(self):
        end=max(120,self.project.end(False)/RATE+60,self.project.data['cursor']/RATE+60)
        width=max(1,self.viewport().width()-self.HEADER)
        self.horizontalScrollBar().setPageStep(width)
        self.horizontalScrollBar().setRange(0,max(0,int(end*self.zoom-width)))
        self.verticalScrollBar().setPageStep(max(1,self.viewport().height()-self.RULER))
        self.verticalScrollBar().setRange(0,max(0,len(self.project.tracks)*self.ROW-(self.viewport().height()-self.RULER)))
        self.active_track=max(0,min(self.active_track,len(self.project.tracks)-1))
        if self.project.locate(self.clip_id)[1] is None:
            self.clip_id=None
        self.viewport().update()

    def x(self,frame):
        return self.HEADER+frame/RATE*self.zoom-self.horizontalScrollBar().value()

    def frame(self,x):
        return max(0,round((x-self.HEADER+self.horizontalScrollBar().value())/self.zoom*RATE))

    def row_y(self,row):
        return self.RULER+row*self.ROW-self.verticalScrollBar().value()

    def row_at(self,y):
        row=int((y-self.RULER+self.verticalScrollBar().value())//self.ROW)
        return row if 0<=row<len(self.project.tracks) else None

    def clip_rect(self,row,c):
        return QRectF(self.x(c['start']),self.row_y(row)+12,max(3,c['length']/RATE*self.zoom),self.ROW-24)

    def hit(self,pos):
        row=self.row_at(pos.y())
        if row is not None and pos.x()>=self.HEADER and pos.y()>=self.RULER:
            for c in reversed(self.project.tracks[row]['clips']):
                if self.clip_rect(row,c).contains(pos):
                    return row,c
        return row,None

    def follow(self):
        x=self.x(self.project.data['cursor'])
        if x>self.viewport().width()-35:
            self.horizontalScrollBar().setValue(int(self.project.data['cursor']/RATE*self.zoom-(self.viewport().width()-self.HEADER)*.75))
        elif x<self.HEADER:
            self.horizontalScrollBar().setValue(int(self.project.data['cursor']/RATE*self.zoom))

    def ensure_row(self,row):
        y=self.row_y(row)
        if y+self.ROW>self.viewport().height():
            self.verticalScrollBar().setValue(int((row+1)*self.ROW-(self.viewport().height()-self.RULER)))
        elif y<self.RULER:
            self.verticalScrollBar().setValue(row*self.ROW)

    def fit(self):
        end=max(10,self.project.end(False)/RATE+2)
        self.project.data['zoom']=max(.5,min(500,(self.viewport().width()-self.HEADER)/end))
        self.refresh()
        self.horizontalScrollBar().setValue(0)

    def paintEvent(self,event):
        p=QPainter(self.viewport())
        w,h=self.viewport().width(),self.viewport().height()
        p.fillRect(self.viewport().rect(),QColor('#0b0e12'))
        first=max(0,self.verticalScrollBar().value()//self.ROW)
        last=min(len(self.project.tracks),first+math.ceil(h/self.ROW)+1)
        for row in range(first,last):
            y=self.row_y(row)
            t=self.project.tracks[row]
            p.fillRect(QRectF(0,y,w,self.ROW),QColor('#14221f' if row==self.active_track else '#111720'))
            p.setPen(QColor('#303945'));p.drawLine(0,int(y+self.ROW),w,int(y+self.ROW))
        # Time grid behind visible clips.
        start=self.frame(self.HEADER)/RATE
        step=10**math.floor(math.log10(max(.01,90/self.zoom)))
        while step*self.zoom<65:step*=2
        t=math.floor(start/step)*step
        p.setPen(QColor('#253039'))
        while self.x(round(t*RATE))<w:
            x=int(self.x(round(t*RATE)))
            if x>=self.HEADER:p.drawLine(x,self.RULER,x,h)
            t+=step
        p.save();p.setClipRect(QRectF(self.HEADER,self.RULER,w-self.HEADER,h-self.RULER))
        for row in range(first,last):
            for c in self.project.tracks[row]['clips']:
                if self.preview and c['id']==self.clip_id:
                    continue
                self.draw_clip(p,row,c,self.project.tracks[row]['muted'])
        if self.preview:
            row,c,valid=self.preview
            self.draw_clip(p,row,c,False,valid)
        p.restore()
        # Pinned lane labels.
        for row in range(first,last):
            y=self.row_y(row);track=self.project.tracks[row]
            p.fillRect(QRectF(0,y,self.HEADER,self.ROW),QColor('#213831' if row==self.active_track else '#171d25'))
            p.setPen(QColor('#e9eff4'))
            name=p.fontMetrics().elidedText(track['name'],Qt.ElideRight,self.HEADER-20)
            p.drawText(12,int(y+28),name)
            p.setPen(QColor('#ff6875' if row==self.active_track else '#637183'))
            p.drawText(14,int(y+49),'● REC' if row==self.active_track else '○ REC')
            p.setPen(QColor('#ffd08c' if track['muted'] else '#9aa8b8'))
            p.drawText(87,int(y+49),'MUTE' if track['muted'] else 'Звук ✓')
            p.setPen(QColor('#9aa8b8'));p.drawText(12,int(y+70),f"Клипов: {len(track['clips'])}")
        # Ruler.
        p.fillRect(QRectF(0,0,w,self.RULER),QColor('#171d25'))
        p.setPen(QColor('#9aa8b8'));p.drawText(12,21,'ДОРОЖКИ / ВРЕМЯ')
        t=math.floor(start/step)*step
        while self.x(round(t*RATE))<w:
            x=int(self.x(round(t*RATE)))
            if x>=self.HEADER:
                p.drawText(x+4,20,f'{int(t//60):02}:{t%60:04.1f}')
            t+=step
        x=self.x(self.project.data['cursor'])
        if x>=self.HEADER:
            p.setPen(QPen(QColor('#ff7182'),1.5));p.drawLine(QPointF(x,0),QPointF(x,h))
            p.setBrush(QColor('#ff7182'));p.drawPolygon(QPolygonF([QPointF(x-5,0),QPointF(x+5,0),QPointF(x,8)]))
        p.setPen(QColor('#303945'));p.drawLine(self.HEADER,0,self.HEADER,h)

    def draw_clip(self,p,row,c,muted,valid=True):
        r=self.clip_rect(row,c)
        if r.right()<self.HEADER or r.left()>self.viewport().width():return
        selected=c['id']==self.clip_id
        p.fillRect(r,QColor('#294e49' if selected else '#123e5b') if not muted else QColor('#30343b'))
        entry=self.peaks.get(c['path'])
        if entry:
            values,source_rate=entry
            lo=max(self.HEADER,int(r.left())+1)
            hi=min(self.viewport().width(),int(r.right()))
            mid=r.center().y()+9
            amp=(r.height()-30)/2
            p.setPen(QColor('#8af0d5' if selected else '#4fc6ee') if not muted else QColor('#7a8591'))
            for x in range(lo,hi):
                source_frame=c['in']+max(0,self.frame(x)-c['start'])
                a=max(0,int(source_frame/RATE*source_rate/1024))
                b=min(len(values),max(a+1,int((source_frame+RATE/self.zoom)/RATE*source_rate/1024)+1))
                if a<b:
                    group=values[a:b]
                    # numpy caches and append-only live lists are both supported.
                    low=min(v[0] for v in group);high=max(v[1] for v in group)
                    p.drawLine(x,int(mid-high*amp),x,int(mid-low*amp))
        p.setPen(QColor('#e9eff4'))
        p.drawText(QRectF(max(r.left()+6,self.HEADER+4),r.top()+3,max(0,min(r.right(),self.viewport().width())-max(r.left()+6,self.HEADER+4)-6),18),Qt.AlignLeft|Qt.AlignVCenter,c['name'])
        p.setPen(QPen(QColor('#ff6875' if not valid else '#70ddc2' if selected else '#35677d'),2 if selected else 1))
        p.setBrush(Qt.NoBrush);p.drawRect(r.adjusted(1,1,-1,-1))
        if selected and not self.locked:
            for x in (r.left(),r.right()):
                p.fillRect(QRectF(x-4,r.center().y()-13,8,26),QColor('#70ddc2'))

    def mousePressEvent(self,event):
        self.setFocus()
        if self.locked:return
        pos=event.position()
        row,c=self.hit(pos)
        if pos.x()<self.HEADER:
            if row is not None and pos.y()>=self.RULER:
                self.active_track=row
                if pos.x()>80 and 32<pos.y()-self.row_y(row)<58:
                    self.project.checkpoint()
                    self.project.tracks[row]['muted']=not self.project.tracks[row]['muted']
                    self.changed.emit()
                self.selected.emit(self.clip_id)
                self.viewport().update()
            return
        if event.button()==Qt.RightButton:
            if c:
                self.clip_id=c['id'];self.active_track=row
                self.selected.emit(self.clip_id);self.viewport().update()
            return
        if event.button()!=Qt.LeftButton:return
        self.clip_id=c['id'] if c else None
        if row is not None:self.active_track=row
        self.project.data['cursor']=self.frame(pos.x())
        self.seek.emit(self.project.data['cursor'])
        self.selected.emit(self.clip_id)
        if c:
            r=self.clip_rect(row,c)
            mode='left' if abs(pos.x()-r.left())<10 else 'right' if abs(pos.x()-r.right())<10 else 'move'
            self.press=(pos,row,dict(c),mode)
            self.dragging=False
        self.viewport().update()

    def mouseMoveEvent(self,event):
        if self.locked:return
        pos=event.position()
        if self.press:
            origin,row,c,mode=self.press
            if not self.dragging and (pos-origin).manhattanLength()<QApplication.startDragDistance():return
            self.dragging=True
            delta=round((pos.x()-origin.x())/self.zoom*RATE)
            proposed=dict(c);target=row
            if mode=='move':
                proposed['start']=max(0,c['start']+delta)
                target=self.row_at(pos.y())
                target=row if target is None else target
            elif mode=='left':
                delta=max(-c['in'],-c['start'],min(c['length']-1,delta))
                proposed['start']+=delta;proposed['in']+=delta;proposed['length']-=delta
            else:
                proposed['length']=max(1,min(c['source_frames']-c['in'],c['length']+delta))
            valid=self.project.fits(target,proposed['start'],proposed['length'],c['id'])
            self.preview=(target,proposed,valid)
            self.viewport().update()
        else:
            row,c=self.hit(pos)
            if c:
                r=self.clip_rect(row,c)
                edge=min(abs(pos.x()-r.left()),abs(pos.x()-r.right()))<10
                self.viewport().setCursor(Qt.SizeHorCursor if edge else Qt.OpenHandCursor)
            else:self.viewport().setCursor(Qt.ArrowCursor)

    def mouseReleaseEvent(self,event):
        if self.preview and not self.locked:
            target,c,valid=self.preview
            if valid:
                self.project.edit(c['id'],target,c['start'],c['in'],c['length'])
                self.active_track=target
                self.changed.emit()
            else:self.notice.emit('Перемещение отменено: клипы на одной дорожке не должны пересекаться.')
        self.press=None;self.preview=None;self.dragging=False
        self.refresh();self.selected.emit(self.clip_id)

    def contextMenuEvent(self,event):
        if self.locked:return
        row,c=self.hit(event.pos())
        if not c:return
        self.clip_id=c['id'];self.active_track=row
        self.selected.emit(self.clip_id);self.viewport().update()
        menu=QMenu(self)
        for text,signal in [('Прослушать клип',self.clipPlayRequested),('Сохранить выделенный клип',self.clipSaveRequested),('Переименовать',self.renameRequested),('Удалить\tDelete',self.deleteRequested)]:
            menu.addAction(text,signal.emit)
        menu.exec(event.globalPos())

    def mouseDoubleClickEvent(self,event):
        if event.position().x()<self.HEADER and not self.locked:
            row=self.row_at(event.position().y())
            if row is not None:
                from PySide6.QtWidgets import QInputDialog
                t=self.project.tracks[row]
                name,ok=QInputDialog.getText(self,'Имя дорожки','Название',text=t['name'])
                if ok and name.strip():
                    self.project.checkpoint();t['name']=name.strip();self.changed.emit();self.refresh()

    def keyPressEvent(self,event):
        if self.locked:return
        if event.key()==Qt.Key_Delete:self.deleteRequested.emit()
        elif event.matches(QKeySequence.Undo):self.undoRequested.emit()
        elif event.matches(QKeySequence.Redo):self.redoRequested.emit()
        elif event.key()==Qt.Key_Space:self.playRequested.emit()
        else:super().keyPressEvent(event)

    def wheelEvent(self,event):
        if event.modifiers() & Qt.ControlModifier:
            fraction=event.position().x()-self.HEADER
            anchor=(fraction+self.horizontalScrollBar().value())/self.zoom
            self.project.data['zoom']=min(500,max(.5,self.zoom*(1.2 if event.angleDelta().y()>0 else 1/1.2)))
            self.refresh()
            self.horizontalScrollBar().setValue(round(anchor*self.zoom-fraction))
        elif event.modifiers() & Qt.ShiftModifier:
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value()-event.angleDelta().y()*2)
        else:
            self.verticalScrollBar().setValue(self.verticalScrollBar().value()-event.angleDelta().y())
        event.accept()
