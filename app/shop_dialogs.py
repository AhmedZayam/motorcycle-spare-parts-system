"""Modal windows with explicit cancellation and a safe default for confirmations."""
import tkinter as tk
from tkinter import ttk, simpledialog
from .workspace_ui import NAVY,TEAL

class Dialog(simpledialog.Dialog):
    def __init__(self,parent,title=None):
        self.ui=getattr(parent._root(),'display_ui',None)
        super().__init__(parent,self.ui.tr(title) if self.ui else title)

    def buttonbox(self):
        bar=ttk.Frame(self,padding=12)
        bar.pack(fill='x')
        ttk.Button(bar,text='OK',style='Accent.TButton',command=self.ok).pack(side='right')
        ttk.Button(bar,text='Cancel',command=self.cancel).pack(side='right',padx=6)
        self.bind('<Return>',self.ok)
        self.bind('<Escape>',self.cancel)

class Prompt(Dialog):
    def __init__(self,parent,title,message,kind,options):
        self.caption=title
        self.message=message
        self.kind=kind
        self.options=options
        super().__init__(parent,title)

    def body(self,master):
        self.configure(background='white')
        master.configure(background='white')
        color={'error':'#b4232d','warning':'#97510c'}.get(self.kind,NAVY)
        self.banner=tk.Label(master,bg=color,fg='white',anchor='w',padx=16,pady=10)
        self.banner.pack(fill='x')
        box=ttk.Frame(master,padding=(16,14))
        box.pack(fill='both',expand=True)
        self.copy=ttk.Label(box,wraplength=500)
        self.copy.pack(fill='x')
        self.render()
        if self.kind=='input':
            self.field=ttk.Entry(box,width=38,show=self.options.get('show',''))
            self.field.pack(fill='x',pady=(12,0))
            self.field.insert(0,self.options.get('initialvalue') or '')
            self.field.select_range(0,'end')
            return self.field

    def render(self):
        tr=self.ui.tr if self.ui else str
        self.banner.configure(text=tr(self.caption),font=(self.ui.face if self.ui else 'Segoe UI',14,'bold'))
        self.copy.configure(text=tr(self.message),justify='right' if self.ui and self.ui.urdu else 'left')

    def switch(self):
        self.ui.change(None)
        self.render()
        self.toggle.configure(text='English' if self.ui.urdu else 'اردو')
        self.ui.paint(self.toggle,self.toggle.cget("text"),TEAL,80)
        self.title(self.ui.tr(self.caption))
        self.ui.update(self.banner)
        self.ui.update(self.copy)
        self.geometry('')

    def buttonbox(self):
        bar=ttk.Frame(self,padding=(16,6,16,14))
        bar.pack(fill='x')
        if self.ui:
            self.toggle=tk.Button(bar,text='English' if self.ui.urdu else 'اردو',command=self.switch,relief='flat',fg=TEAL,bg='white',font=('Jameel Noori Nastaleeq',13))
            self.toggle._fixed=True
            self.ui.paint(self.toggle,self.toggle.cget("text"),TEAL,80)
            self.toggle.pack(side='left')
        question=self.kind=='question'
        if question or self.kind=='input':
            cancel=ttk.Button(bar,text='No' if question else 'Cancel',command=self.cancel)
            cancel.pack(side='right',padx=(8,0))
            if question: self.initial_focus=cancel
        accept=ttk.Button(bar,text='Yes' if question else 'OK',style='Accent.TButton',command=self.ok)
        accept.pack(side='right')
        self.bind('<Escape>',self.cancel)
        self.bind('<Return>',self.cancel if question else self.ok)

    def apply(self):
        self.result=self.field.get() if self.kind=='input' else True

def _prompt(kind,title,message,**options):
    parent=options.pop('parent',None) or tk._default_root
    if options.get('detail'): message=str(message)+'\n\n'+str(options['detail'])
    return Prompt(parent.winfo_toplevel(),str(title),str(message),kind,options).result

def askstring(title,prompt,**kw): return _prompt('input',title,prompt,**kw)
def askyesno(title,message,**kw): return bool(_prompt('question',title,message,**kw))
def showinfo(title,message,**kw): return _prompt('info',title,message,**kw)
def showwarning(title,message,**kw): return _prompt('warning',title,message,**kw)
def showerror(title,message,**kw): return _prompt('error',title,message,**kw)
