"""Measure long-range reads, native chart rendering and report costs offline."""
from __future__ import annotations
import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import json
import time
import statistics
from pathlib import Path

import psutil
from PySide6.QtWidgets import QApplication

from app.history import range_data
from app.reports import generate
from app.storage import Database, VERSION
from app.timeutil import DAY
from app.ui.charts import ChartPanel
from app.ui.theme import apply
from tools.benchmark import START


def main():
    app=QApplication([])
    apply(app)
    root=Path(__file__).resolve().parents[1]/"qa"/f"synthetic-30d-v{VERSION}"
    db=Database(root/"offline-only.db")
    assert db.get("fixture")=="OFFLINE TEST ONLY" and db.get("through")==43200
    end=START+DAY*30
    p=psutil.Process()
    start=time.perf_counter()
    v=range_data(db,START,end)
    stats={"history_s":time.perf_counter()-start,"loaded_bytes":p.memory_info().rss}
    v.update(incidents=[],changes=[],staff=[],now_ms=end,seconds=2592000,settings={})
    w=ChartPanel(print)
    w.resize(1200,800)
    start=time.perf_counter()
    w.refresh(v)
    w.show()
    app.processEvents()
    app.processEvents()
    pic=w.grab()
    stats.update(draw_s=time.perf_counter()-start,chart_bytes=p.memory_info().rss)
    pic.save(str(root/"fixture-chart.png"))
    frames=[]
    for i in range(20):
        t=time.perf_counter()
        w.set_cursor(end-i*1000000)
        app.processEvents()
        w.grab()
        frames.append((time.perf_counter()-t)*1000)
    stats.update(frame_ms=statistics.mean(frames),median_frame_ms=statistics.median(frames),
                 frame_max_ms=max(frames))
    print(json.dumps(stats),flush=True)
    start=time.perf_counter()
    output=generate(db,root,START,end,site="OFFLINE TEST ONLY",report="technical",fmt="pdf")
    stats.update(technical_seconds=time.perf_counter()-start,pdf_bytes=output.stat().st_size,
                 end_rss=p.memory_info().rss)
    (root/"views.json").write_text(json.dumps(stats,indent=2))
    print(json.dumps(stats),flush=True)


if __name__=="__main__":
    main()
