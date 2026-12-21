"""Resolution-independent VERA mark shared by the dashboard, tray and build."""
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QIcon, QPen, QPainter, QColor, QPixmap


def mark(size):
    canvas=QPixmap(size,size)
    canvas.fill(Qt.GlobalColor.transparent)
    p=QPainter(canvas)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size/32,size/32)
    p.setPen(QPen(QColor("#354156"),1))
    p.setBrush(QColor("#141C28"))
    p.drawRoundedRect(QRectF(0.5,0.5,31,31),7,7)
    for x,color in ((7,"#579DFF"),(25,"#A78BFA")):
        pen=QPen(QColor(color),3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(x,7),QPointF(16,24))
    p.setBrush(QColor("#F2F5FA"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(16,24),3,3)
    p.end()
    return canvas


def icon():
    obj=QIcon()
    for n in (16,20,24,32,48,64,128,256):
        obj.addPixmap(mark(n))
    return obj
