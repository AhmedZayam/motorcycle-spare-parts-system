import sqlite3,time,traceback,subprocess
import app.workspace_ui as ui
from app.collective_desktop import CollectiveDesktop
from app.collective_inventory import connect_collective
from app import shop_dialogs
from app.workspace_ui import EMPTY
from pathlib import Path
import tempfile,shutil
tmp=tempfile.TemporaryDirectory()
ui.PREF=Path(tmp.name)/'settings.json'
db=Path(tmp.name)/'test.db'
shutil.copyfile('database/shop_collective_template_v204.db',db)
conn=connect_collective(db)
r=CollectiveDesktop(conn)
errors=[]
def err(*args):
    traceback.print_exception(*args)
    errors.append(args)
r.report_callback_exception=err
def pump():
    for _ in range(12):r.update();time.sleep(.02)
def snap(name):
    if __import__('os').environ.get('MSPS_CAPTURE')=='1':subprocess.run(['import','-window','root','-resize','850','../'+name+'.png'])
pump()
snap('dash')
for p in r.page_choices.values():
    r.tabs.select(p);pump()
    print(p.title,p.content,flush=True)
    assert p.content, [c.cget('text') for c in p.notice.winfo_children()]
r.tabs.select(r.sales);pump()
t=r.sales.content
t.go_to_step(1,validate=False);pump()
assert t.stock_notice.winfo_ismapped()
snap('invoice')
t.open_inventory();pump()
assert r.inventory.content.current=='products'
r.display_ui.change(None);pump()
snap('ur')
r.display_ui.change(None)
t.product.event_generate('<Control-MouseWheel>',delta=120)
pump()
assert r.display_ui.zoom == 110
r.display_ui.change(0)
assert r.display_ui.zoom==100
r.tabs.select(r.sales);pump()
r.display_ui.change(None);pump()
assert t.notice_label.cget("text")==ui.UR[EMPTY]
snap('invoice_ur')
r.display_ui.change(None);pump()
assert t.notice_label.cget("text")==EMPTY
r.after(300,lambda:next(w for w in r.winfo_children() if isinstance(w,shop_dialogs.Prompt)).ok())
assert shop_dialogs.askstring("Business login","Username:",initialvalue="test",parent=r)=="test"
r.after(300,lambda:next(w for w in r.winfo_children() if isinstance(w,shop_dialogs.Prompt)).cancel())
assert not shop_dialogs.askyesno('Test','Cancel?',parent=r)
r.destroy()
conn.close()
assert not errors
