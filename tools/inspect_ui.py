"""Render native screens and exercise navigation without starting a second recorder."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication,QPushButton,QLabel,QAbstractButton,QTableWidget,QWidget
from PySide6.QtCore import QEventLoop, Qt,QPointF,QRectF
from PySide6.QtGui import QPainter,QColor,QPixmap

from app.settings import home
from app.storage import Database
from app.ui.common import prepare_fonts
from app.ui.theme import apply
from app.ui.dashboard import Dashboard
from app.ui.shell import PAGES
from app.view import ViewBuilder


def capture(app,w,dir,name):
    app.processEvents()
    app.processEvents()
    pix=w.grab()
    if not pix.save(str(dir/(name+".png"))):
        raise IOError("Screenshot write failed")
    return pix


def inspect_active(w,name):
    out=[]
    for widget in w.findChildren(QPushButton)+w.findChildren(QLabel):
        if not widget.isVisible() or (isinstance(widget,QLabel) and widget.wordWrap()):
            continue
        if widget.width()<20 or not widget.text():
            continue
        required=widget.fontMetrics().horizontalAdvance(widget.text())
        if widget.width()+3<required and widget.width()<1000:
            out.append((type(widget).__name__,widget.text()[:35],widget.width(),required))
    if out:
        print(name,"possible clipped labels",out[:12])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=Path("qa/empty"))
    parser.add_argument("--local",action="store_true")
    parser.add_argument("--name",default="audit")
    parser.add_argument("--size",default="1366x768")
    parser.add_argument("--pages",nargs="*")
    parser.add_argument("--setup",action="store_true")
    parser.add_argument("--scheme",choices=["light","dark"])
    parser.add_argument("--bs",action="store_true")
    args=parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.ERROR)
    errors=[]
    def hook(tp,val,tb):
        errors.append((tp,val))
        sys.__excepthook__(tp,val,tb)
    sys.excepthook=hook
    app=QApplication([])
    if args.scheme:
        app.styleHints().setColorScheme(Qt.ColorScheme.Light if args.scheme=="light" else Qt.ColorScheme.Dark)
    prepare_fonts(app)
    apply(app)
    folder=Path("qa")/args.name
    folder.mkdir(exist_ok=True,parents=True)
    db=Database((home() if args.local else args.root)/"vera.sqlite3")
    if not args.local:
        db.initialize()
    v=ViewBuilder(db).fetch()
    if args.bs:
        v["settings"]={**v["settings"],"language":"bs"}
    w=Dashboard(db,live=False,first_run=False)
    width,height=map(int,args.size.split("x"))
    w.resize(width,height)
    w.accept(v)
    w.show()
    print("Requested",width,height,"logical",w.width(),w.height(),"scale",w.devicePixelRatio(),
          "scheme",app.styleHints().colorScheme(),flush=True)
    start=time.perf_counter()
    pages=args.pages or list(PAGES)
    sheet=None
    for i,key in enumerate(pages+["manager"]):
        if i%6==0:
            sheet=QPixmap(1280,3*round(height*640/width))
            sheet.fill(QColor("#080B11"))
        if key=="manager":
            w.accept({**v,"mode":"manager"})
            key_page="overview"
        else:
            key_page=key
        w.ensure(key_page)
        w.navigate(key_page)
        page=w.pages[key_page]
        page.refresh(w.view)
        until=time.perf_counter()+1
        while w.callbacks and time.perf_counter()<until:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents,10)
        pic=capture(app,w,folder,key)
        print(key,pic.width(),pic.height(),round((time.perf_counter()-start)*1000),"ms",flush=True)
        inspect_active(w,key)
        p=QPainter(sheet)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(QRectF((i%2)*640,((i%6)//2)*sheet.height()/3,640,sheet.height()/3),pic,QRectF(pic.rect()))
        p.end()
        if i%6==5 or i==len(pages):
            sheet.save(str(folder/("sheet-"+str(i//6)+".png")))
        start=time.perf_counter()
    if args.setup:
        w.open_setup()
        for i in range(4):
            w.setup.tabs.setCurrentIndex(i)
            capture(app,w.setup,folder,"setup-"+str(i))
        w.setup.hide()
    w.pool.waitForDone(10000)
    w.closed=True
    w.close()
    app.processEvents()
    if errors:
        raise RuntimeError(f"{len(errors)} uncaught Qt errors")


if __name__=="__main__":
    main()
