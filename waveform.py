import math
from PySide6.QtCore import Qt, Signal, QRectF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class Waveform(QWidget):
    trimmed = Signal(float, float)
    seek = Signal(float)
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(155)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.peaks = []
        self.duration = 0.
        self.rate = 48000
        self.left = 0.
        self.right = 0.
        self.position = 0.
        self.offset = 0.
        self.span = 10.
        self.drag = None
        self.locked = False

    def load(self, peaks, duration, rate, left=0, right=None):
        self.peaks, self.duration, self.rate = peaks, duration, rate
        self.left, self.right = left, duration if right is None else right
        self.position = left
        self.fit()

    def fit(self):
        self.offset = 0.
        self.span = max(1., self.duration)
        self.update()

    def x(self, t):
        return 16+(t-self.offset)/self.span*max(1, self.width()-32)

    def t(self, x):
        return min(self.duration, max(0., self.offset+(x-16)/max(1,self.width()-32)*self.span))

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#0b0e12'))
        w, h = self.width(), self.height()
        mid = (h+26)/2
        p.setPen(QColor('#303945'))
        p.drawLine(16, int(mid), w-16, int(mid))
        step = 10**math.floor(math.log10(max(.01, self.span/8)))
        while self.span/step > 12:
            step *= 2
        t = math.ceil(self.offset/step)*step
        while t <= self.offset+self.span:
            x = int(self.x(t))
            p.setPen(QColor('#222a35'))
            p.drawLine(x, 26, x, h)
            p.setPen(QColor('#9aa8b8'))
            p.drawText(x+3, 18, f'{t:.1f} с')
            t += step
        n = len(self.peaks)
        p.setPen(QColor('#70ddc2'))
        for x in range(16, w-16):
            t0 = self.offset+(x-16)/max(1,w-32)*self.span
            t1 = t0+self.span/max(1,w-32)
            a = max(0, int(t0*self.rate/1024))
            b = min(n, max(a+1, int(t1*self.rate/1024)+1))
            if a < b:
                group = self.peaks[a:b]
                lo, hi = min(v[0] for v in group), max(v[1] for v in group)
                p.drawLine(x, int(mid-hi*(h-48)/2), x, int(mid-lo*(h-48)/2))
        lx, rx = self.x(self.left), self.x(self.right)
        p.fillRect(QRectF(0,26,max(0,lx),h-26),QColor(0,0,0,155))
        p.fillRect(QRectF(max(0,rx),26,max(0,w-rx),h-26),QColor(0,0,0,155))
        if self.duration and not self.locked:
            p.setPen(QPen(QColor('#70ddc2'),2))
            for x in (lx,rx):
                p.drawLine(int(x),26,int(x),h-3)
                p.fillRect(QRectF(x-5,mid-16,10,32),QColor('#70ddc2'))
        p.setPen(QPen(QColor('#ff6875'),2))
        px = int(self.x(self.position))
        p.drawLine(px,24,px,h)
        if not n:
            p.setPen(QColor('#9aa8b8'))
            p.drawText(self.rect(),Qt.AlignCenter,'Нажмите «Запись» — здесь появится звуковая волна')

    def mousePressEvent(self,event):
        self.setFocus()
        if self.locked or not self.duration:
            return
        x = event.position().x()
        if abs(x-self.x(self.left)) < 12:
            self.drag='left'
        elif abs(x-self.x(self.right)) < 12:
            self.drag='right'
        else:
            self.position=max(self.left,min(self.right,self.t(x)))
            self.seek.emit(self.position)
        self.update()

    def mouseMoveEvent(self,event):
        x=event.position().x()
        if self.drag:
            value=self.t(x)
            if self.drag=='left':
                self.left=min(value,self.right-min(.01,self.duration))
            else:
                self.right=max(value,self.left+min(.01,self.duration))
            self.update()
        else:
            hit=min(abs(x-self.x(self.left)),abs(x-self.x(self.right)))<12
            self.setCursor(Qt.SizeHorCursor if hit and not self.locked else Qt.ArrowCursor)

    def mouseReleaseEvent(self,event):
        if self.drag:
            self.trimmed.emit(self.left,self.right)
        self.drag=None

    def wheelEvent(self,event):
        if not self.duration:
            return
        if event.modifiers() & Qt.ShiftModifier:
            self.offset -= event.angleDelta().y()/120*self.span*.12
        else:
            fraction=(event.position().x()-16)/max(1,self.width()-32)
            anchor=self.offset+fraction*self.span
            self.span=max(.1,min(max(1,self.duration),self.span*(.8 if event.angleDelta().y()>0 else 1.25)))
            self.offset=anchor-fraction*self.span
        self.offset=max(0,min(max(0,self.duration-self.span),self.offset))
        self.update()
