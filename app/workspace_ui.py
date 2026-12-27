"""Desktop presentation only. Preferences are independent of accounting data."""
import json
import os
import tkinter as tk
from tkinter import font, ttk
from PIL import Image, ImageDraw, ImageTk, ImageFont, features
from functools import lru_cache
from collections import OrderedDict
from .runtime_paths import configuration_directory,bundle_root
from . import collective_theme as theme
from .urdu import UR

UR_VALUES = frozenset(UR.values())
TEXT_WIDGETS = (ttk.Label, ttk.Button, ttk.Checkbutton, ttk.Radiobutton, ttk.LabelFrame, tk.Label, tk.Button)

@lru_cache(maxsize=24)
def face(size):
    return ImageFont.truetype(str(bundle_root()/'app/fonts/Jameel.ttf'),size)

@lru_cache(maxsize=600)
def shape_mask(text,px,limit):
    f=face(px)
    lines=[]
    line=''
    for word in text.split():
        trial=(line+' '+word).strip()
        if line and f.getlength(trial,direction='rtl')>limit:
            lines.append(line)
            line=word
        else: line=trial
    lines.append(line)
    rects=[f.getbbox(t,direction='rtl') for t in lines]
    width=max(b[2]-b[0] for b in rects)+8
    height=sum(b[3]-b[1]+8 for b in rects)
    im=Image.new('L',(width,height))
    pen=ImageDraw.Draw(im)
    y=4
    for t,b in zip(lines,rects):
        pen.text((width-4-b[2],y-b[1]),t,font=f,fill=255,direction='rtl')
        y+=b[3]-b[1]+8
    return im

@lru_cache(maxsize=1200)
def mask_path(text,limit):
    import hashlib
    return bundle_root()/'app/fonts/labels'/(hashlib.sha256((text+str(limit)).encode()).hexdigest()[:20]+'.png')

@lru_cache(maxsize=600)
def prepared_mask(text,px,limit):
    # The bundle includes shaped Jameel masks. Avoid shaping every caption
    # on the GUI thread; scale them just as on Windows without RAQM.
    path=mask_path(text,limit)
    if path.is_file():
        with Image.open(path) as src:
            return src.resize((max(1,round(src.width*px/22)),max(1,round(src.height*px/22))),Image.Resampling.LANCZOS)
    if features.check('raqm'):
        return shape_mask(text,px,limit)
    return None

def nastaleeq(master,text,px,color,limit):
    mask=prepared_mask(text,px,limit)
    if mask is None: return None
    im=Image.new('RGBA',mask.size,color)
    im.putalpha(mask)
    return ImageTk.PhotoImage(im,master=master)

NAVY='#061e36' 
TEAL='#007d72'
PREF=configuration_directory()/'display.json'
EMPTY='No products have been added yet. Add your first product in Inventory, then receive stock.'
UNAVAILABLE='No active products have available stock. Check Current Stock or receive a delivery.'

def catalogue_notice(conn, rows):
    if rows:
        return ''
    return UNAVAILABLE if conn.execute('SELECT EXISTS(SELECT 1 FROM products)').fetchone()[0] else EMPTY

def read_settings():
    try:
        data=json.loads(PREF.read_text(encoding='utf8'))
        return data.get('urdu') is True, max(75,min(200,int(data.get('zoom',100))))
    except (OSError,ValueError,TypeError,AttributeError,OverflowError):
        return False,100

def icon(root,index):
    im=Image.new('RGBA',(96,96))
    d=ImageDraw.Draw(im)
    def line(*points):
        d.line(points,fill='white',width=7,joint='curve')
    if index==0:
        line(9,43,48,10,87,43,78,43,78,83,56,83,56,56,39,56,39,83,18,83,18,43,9,43)
    elif index==1:
        for x in (34,65):
            d.ellipse((x-13,12,x+13,39),outline='white',width=6)
            d.arc((x-25,48,x+25,98),180,360,fill='white',width=6)
        line(8,73,88,73)
    elif index==2:
        for x,y in [(38,12),(38,28),(38,44),(8,46),(8,62)]:
            d.ellipse((x,y,x+47,y+20),fill=NAVY,outline='white',width=6)
    elif index==3:
        line(10,82,88,82)
        for x,y in [(23,55),(48,35),(73,13)]: line(x,77,x,y)
    elif index==4:
        line(48,8,85,27,85,68,48,88,11,68,11,27,48,8)
        line(11,27,48,48,85,27)
        line(48,48,48,88)
    elif index==5:
        for y in (58,35,12): d.ellipse((15,y,81,y+24),outline='white',width=6)
        line(15,24,15,70)
        line(81,24,81,70)
    elif index==7:
        line(14,44,14,83,82,83,82,44)
        line(7,40,19,12,77,12,89,40,7,40)
        line(36,83,36,58,60,58,60,83)
    else:
        d.ellipse((28,10,68,50),outline='white',width=7)
        line(10,85,16,66,34,58,62,58,80,66,86,85,10,85)
    size=42 if index==7 else 21
    return ImageTk.PhotoImage(im.resize((size,size),Image.Resampling.LANCZOS),master=root)

def native_controls(s):
    # Use the same native clam elements as the pre-redesign interface.
    # A stretched image border was being tiled on every button expose.
    for name,color,hover,edge in [('TButton','white','#edf4fa','#ccd6e2'),('Accent.TButton',TEAL,'#00685d',TEAL),
            ('WorkspaceActive.TButton',TEAL,'#00685d',TEAL),('Workspace.TButton','#edf2f8','#dee9f2','#dbe4ed'),
            ('Danger.TButton','#b4232d','#921722','#b4232d'),('Rail.TButton',NAVY,'#163654',NAVY),
            ('Selected.TButton',TEAL,'#00685d',TEAL)]:
        rail=name in ('Rail.TButton','Selected.TButton')
        fg=NAVY if name in ('TButton','Workspace.TButton') else 'white'
        theme._button_skin(None,s,name,color,hover,hover,fg,edge)
        s.configure(name,padding=(11,8))
        if rail:
            s.configure(name,anchor='w',padding=(10,10),width=1)
            s.map(name,foreground=[('!disabled','white')])
    s.layout('Shell.TNotebook.Tab',[])
    s.configure('Shell.TNotebook',borderwidth=0,tabmargins=0,background='#eef2f6')
    s.configure('Footer.TLabel',background='white',foreground='#35516b')
    s.configure('TLabelframe',background='white',bordercolor='#d4deea')
    s.configure('TLabelframe.Label',background='white')
    s.configure('TFrame',background='white')
    for n in ('TLabel','TCheckbutton','TRadiobutton','DashboardMuted.TLabel'):
        s.configure(n,background='white')

class Display:
    def __init__(self,root):
        self.root=root
        root.display_ui=self
        self.urdu,self.zoom=read_settings()
        if os.name=='nt':
            import ctypes
            ctypes.windll.gdi32.AddFontResourceExW(str(bundle_root()/'app/fonts/Jameel.ttf'),16,0)
        self.style=theme.apply_collective_theme(root)
        native_controls(self.style)
        self.buttons={}
        self._epoch=0
        self._repaint_job=None
        self._photo_cache=OrderedDict()
        self._popup_signature=None
        self._caption_signature=None
        self._rail_signatures={}
        self.shaping=features.check('raqm') or (bundle_root()/'app/fonts/labels').is_dir()
        self.scale()
        root.bind_all('<Map>',self.mapped,add='+')
        for seq,delta in [('<Control-plus>',10),('<Control-equal>',10),('<Control-minus>',-10),
                          ('<Control-0>',0),('<Control-KP_Add>',10),('<Control-KP_Subtract>',-10)]:
            root.bind_class('ShopZoom',seq,lambda event,d=delta:self.change(d))
        root.bind_class('ShopZoom','<Control-MouseWheel>',lambda e:self.change(10 if e.delta>0 else -10))
        self.images=[icon(root,i) for i in range(8)]
        root.bind_all('<ButtonRelease-1>', self.defer,add='+')
        root.bind_all('<KeyRelease>',self.defer,add='+')

    def defer(self,e):
        # Page selection maps the new controls and syncs the rail directly.
        # Scanning the destination again after each click duplicates that work.
        if not self.urdu or e.widget in self.buttons.values(): return
        if isinstance(e.widget,(ttk.Button,tk.Button)) and self._repaint_job is None:
            self._repaint_job=self.root.after_idle(self.repaint)

    def repaint(self):
        self._repaint_job=None
        if self.urdu and hasattr(self.root,'tabs'):
            page=self.root.tabs.select()
            if page: self.walk(self.root.nametowidget(page),visible_only=True)

    def tr(self,text):
        return UR.get(text,text) if self.urdu else text

    def scale(self):
        factor=self.zoom/100
        self.face='Jameel Noori Nastaleeq' if self.urdu else theme.FONT
        self.size=round((13 if self.urdu else 10)*factor)
        for n in ('TkDefaultFont','TkTextFont','TkHeadingFont','TkMenuFont'):
            font.nametofont(n,root=self.root).configure(family=theme.FONT,size=round(10*factor))
        for n in ('.','TLabel','TButton','TCheckbutton','TRadiobutton','TLabelframe.Label','Page.TLabel','Section.TLabel',
                  'DashboardPanel.TLabel','DashboardMuted.TLabel','Accent.TButton','Workspace.TButton','WorkspaceActive.TButton',
                  'Rail.TButton','Selected.TButton','Danger.TButton','Treeview.Heading','MetricTitle.TLabel','MetricValue.TLabel','Footer.TLabel'):
            extra=7 if n in ('Page.TLabel','MetricValue.TLabel') else 2 if n=='Section.TLabel' else 0
            size=self.size+round(extra*factor)
            if n in ('Rail.TButton','Selected.TButton'): size=min(size,15 if self.urdu else 12)
            self.style.configure(n,font=(self.face,size,'normal' if self.urdu or n in ('.','TLabel','DashboardMuted.TLabel','Footer.TLabel') else 'bold'))
        self.style.configure('Treeview',font='TkDefaultFont',rowheight=round(34*factor))
        self.style.configure('Rail.TButton',font=(theme.FONT,10))
        self.style.configure('Selected.TButton',font=(theme.FONT,10,'bold'))
        if hasattr(self,'reset'): self.reset.configure(text=f'{self.zoom}%')

    def change(self,delta):
        before=(self.urdu,self.zoom)
        if delta is None: self.urdu=not self.urdu
        else: self.zoom=max(75,min(200,self.zoom+delta)) if delta else 100
        if before==(self.urdu,self.zoom): return 'break'
        self._epoch+=1
        self.scale()
        self.walk(self.root)
        if hasattr(self,'lang'):
            self.lang.configure(text='English' if self.urdu else 'اردو')
            self.language_button()
            self.sync()
        try:
            PREF.parent.mkdir(parents=True,exist_ok=True)
            PREF.write_text(json.dumps(dict(urdu=self.urdu,zoom=self.zoom)),encoding='utf8')
        except OSError: pass
        return 'break'

    def walk(self,w,visible_only=False):
        if visible_only and w is not self.root and not w.winfo_ismapped(): return
        self.update(w)
        for child in w.winfo_children(): self.walk(child,visible_only)

    def mapped(self,event):
        w=event.widget
        if isinstance(w,tk.Misc):
            if not getattr(w,'_shop_zoom_bound',False):
                tags=w.bindtags()
                if 'ShopZoom' not in tags: w.bindtags(('ShopZoom',)+tags)
                w._shop_zoom_bound=True
            # At default English, ordinary widgets already use the correct
            # styles. At other settings only a changed widget needs work.
            if isinstance(w,(ttk.Treeview,)+TEXT_WIDGETS):
                self.update(w)

    def update(self,w):
        if getattr(w,'_fixed',False): return
        if isinstance(w,ttk.Treeview):
            if not self.urdu and not hasattr(w,'_headings_en'): return
            original=getattr(w,'_headings_en',{})
            for col in w['columns']:
                title=w.heading(col,'text')
                if title not in UR_VALUES: original[col]=title
                value=self.tr(original.get(col,title))
                if title!=value: w.heading(col,text=value)
            w._headings_en=original
            return
        if not isinstance(w,TEXT_WIDGETS): return
        if not self.urdu and self.zoom==100 and not hasattr(w,'_display_state') and not hasattr(w,'_shaped'):
            return
        current=str(w.cget('text'))
        is_ttk=isinstance(w,ttk.Widget)
        style=str(w.cget('style')) if is_ttk else ''
        if isinstance(w,ttk.Button) and style in ('Rail.TButton','Selected.TButton'):
            if w not in self.buttons.values():
                self.paint(w,self.tr('Business profile'),'white',175)
            return
        variable=str(w.cget('textvariable')) if not isinstance(w,ttk.LabelFrame) else ''
        signature=(self._epoch,current,style,variable)
        if getattr(w,'_display_state',None)==signature: return
        if variable:
            if isinstance(w,(tk.Label,ttk.Label)) and current in UR:
                self.paint(w,self.tr(current),NAVY,310)
            elif hasattr(w,'_shaped'): self.paint(w,'',NAVY,310)
            w._display_state=signature
            return
        if current not in UR_VALUES: w._english=current
        if not current and hasattr(w,"_initial_img"): return
        source=getattr(w,'_english',current)
        value=self.tr(source)
        if current!=value: w.configure(text=value)
        if isinstance(w,(ttk.Label,ttk.Button,ttk.Checkbutton,ttk.Radiobutton,tk.Label,tk.Button)):
            white=style in ('Accent.TButton','Danger.TButton','WorkspaceActive.TButton') or (isinstance(w,tk.Label) and w.cget('fg')=='white')
            width=560 if len(value)>55 else 310
            if isinstance(w,ttk.Label) and str(w.cget('width'))=='1': width=215
            self.paint(w,value,'white' if white else NAVY,width)
        if isinstance(w,ttk.LabelFrame) and self.shaping and (value!=source or hasattr(w,'_ur_label')):
            if not hasattr(w,'_ur_label'):
                w._ur_label=ttk.Label(w)
            if value!=source:
                self.paint(w._ur_label,value,NAVY,380)
                if str(w.cget('labelwidget'))!=str(w._ur_label): w.configure(labelwidget=w._ur_label)
            elif w.cget('labelwidget'): w.configure(labelwidget='')
        if isinstance(w,(tk.Label,ttk.Label)):
            if not hasattr(w,'_original_font'):
                w._original_font=w.cget('font')
            # Only recompute fonts when the language or zoom changes.
            font_state=(self._epoch,value!=source)
            if getattr(w,'_font_state',None)!=font_state:
                if value!=source: w.configure(font=(self.face,self.size),justify='right')
                elif w._original_font:
                    if not hasattr(w,'_font_details'):
                        f=font.Font(root=self.root,font=w._original_font)
                        w._font_details=(f.actual('family'),f.actual('size'),f.actual('weight'))
                    fam,size,weight=w._font_details
                    w.configure(font=(fam,round(size*self.zoom/100),weight))
                else: w.configure(font='')
                w._font_state=font_state
        w._display_state=(self._epoch,value,style,variable)

    def shell(self):
        r=self.root
        self.rail=tk.Frame(r,bg=NAVY,width=260)
        self.rail.pack(side='left',fill='y')
        self.rail.pack_propagate(False)
        tk.Label(self.rail,image=self.images[7],bg=NAVY).pack(pady=(18,2))
        tk.Label(self.rail,textvariable=r.business_title,fg='white',bg=NAVY,font=(theme.FONT,15,'bold'),wraplength=246).pack(pady=(0,14))
        tk.Frame(self.rail,height=1,bg='#354d64').pack(fill='x',padx=14,pady=5)
        self.links=tk.Frame(self.rail,bg=NAVY)
        self.links.pack(fill='x')
        ttk.Button(self.rail,text='Business profile',image=self.images[6],compound='left',style='Rail.TButton',command=r.edit_business_profile).pack(fill='x',padx=8,pady=6)
        bar=ttk.Frame(r,padding=(12,5))
        bar.pack(fill='x',padx=10,pady=(10,6))
        self.menu=ttk.Menubutton(bar,text="☰",width=3)
        self.popup=tk.Menu(self.menu,tearoff=False)
        self.menu.configure(menu=self.popup)
        self.compact=False
        def resize(e):
            if e.widget is not r: return
            small=e.width<1140 or e.height<645
            if self.compact==small: return
            self.compact=small
            if small:
                self.rail.pack_forget()
                self.menu.pack(side='left',before=self.caption,padx=(0,8))
            else:
                self.menu.pack_forget()
                self.rail.pack(side='left',fill='y',before=bar)
        r.bind('<Configure>',resize,add='+')
        self.title=tk.StringVar(r)
        self.caption=ttk.Label(bar,style='Section.TLabel')
        self.caption.pack(side='left')
        for t,d in [('+',10),('100%',0),('−',-10)]:
            b=ttk.Button(bar,text=t,width=5 if not d else 2,command=lambda x=d:self.change(x))
            b.pack(side='right',padx=2)
            if not d: self.reset=b
        self.reset.configure(text=f'{self.zoom}%')
        self.lang=tk.Button(bar,text='English' if self.urdu else 'اردو',font=('Jameel Noori Nastaleeq',13),bg=TEAL,fg='white',relief='flat',padx=14,command=lambda:self.change(None))
        self.lang._fixed=True
        self.lang.pack(side='right',padx=8)
        self.language_button()

    def add(self,page):
        r=self.root
        b=ttk.Button(self.links,image=self.images[min(len(self.buttons),6)],compound='left',style='Rail.TButton',command=lambda:r.tabs.select(page))
        b.pack(fill='x',padx=8,pady=2)
        self.buttons[page]=b
        self.sync()

    def sync(self):
        r=self.root
        selected_page=r.tabs.select()
        entries=tuple((p,r.tabs.tab(p,'text')) for p in self.buttons)
        popup_signature=(self.urdu,entries)
        if self._popup_signature!=popup_signature:
            self.popup.delete(0,'end')
            for p,caption in entries:
                self.popup.add_command(label=self.tr(caption),command=lambda page=p:r.tabs.select(page))
            self.popup.add_command(label=self.tr("Business profile"),command=r.edit_business_profile)
            self._popup_signature=popup_signature
        for p,source in entries:
            b=self.buttons[p]
            caption=self.tr(source)
            selected=selected_page==str(p)
            sig=(caption,selected,self._epoch)
            if self._rail_signatures.get(p)!=sig:
                b.configure(text='  '+caption,style='Selected.TButton' if selected else 'Rail.TButton')
                self.paint(b,caption,'white',175)
                self._rail_signatures[p]=sig
            if selected and self._caption_signature!=(source,self._epoch):
                self.caption.configure(text=source)
                self.update(self.caption)
                self._caption_signature=(source,self._epoch)

    def paint(self,w,text,color,limit):
        if not self.shaping: return
        if any('؀'<=c<='ۿ' for c in text):
            if not hasattr(w,'_initial_img'):
                w._initial_img=w.cget('image')
                w._initial_compound=w.cget('compound')
            size=round(22*self.zoom/100)
            if str(w.cget('style') if isinstance(w,ttk.Widget) else '') in ('Rail.TButton','Selected.TButton'): size=min(size,24)
            key=(text,size,color,limit)
            if getattr(w,'_rendered_key',None)==key: return
            if key in self._photo_cache:
                photo=self._photo_cache[key]
                self._photo_cache.move_to_end(key)
            else:
                photo=nastaleeq(self.root,text,size,color,limit)
                if photo is None: return
                self._photo_cache[key]=photo
                if len(self._photo_cache)>256: self._photo_cache.popitem(last=False)
            w._shaped=photo
            w._rendered_key=key
            w.configure(image=w._shaped,compound='none')
        elif hasattr(w,'_shaped'):
            w.configure(image=w._initial_img,compound=w._initial_compound)
            w._rendered_key=None
            del w._shaped

    def language_button(self):
        self.paint(self.lang,'English' if self.urdu else 'اردو','white',80)

def empty_table(tree,empty,message):
    if not hasattr(tree,'empty_label'):
        tree.empty_label=ttk.Label(tree,text=message,style='DashboardMuted.TLabel')
    if empty: tree.empty_label.place(relx=.5,rely=.63,anchor='center')
    else: tree.empty_label.place_forget()
