"""Visual-only theme for the Collective Edition desktop, independent of data/services."""
import tkinter as tk
from tkinter import ttk, font

BG = '#F5F7FA'
NAVY = '#061E36'
ACCENT = '#007D72'
ACCENT_HOVER = '#06665F'
TEXT = '#1E293B'
MUTED = '#475569'
BORDER = '#DDE5ED'
WHITE = '#FFFFFF'
SELECTED = '#D6F1EE'
FONT = 'Segoe UI'



def _button_skin(root, style, name, normal, hover, pressed, fg, edge):
    """Use native ttk elements, avoiding image stretching on every redraw."""
    style.configure(name, background=normal, foreground=fg, bordercolor=edge,
                    lightcolor=normal, darkcolor=normal, relief='flat', borderwidth=1,
                    font=(FONT, 10, 'bold' if name in ('Accent.TButton', 'Danger.TButton', 'WorkspaceActive.TButton') else 'normal'),
                    padding=(12, 8), width=0, anchor='center')
    style.map(name, background=[('disabled', '#E2E8F0'), ('pressed', pressed), ('active', hover)],
              foreground=[('disabled', '#64748B'), ('!disabled', fg)],
              bordercolor=[('focus', '#27A6B6'), ('!focus', edge)],
              lightcolor=[('disabled', '#E2E8F0'), ('pressed', pressed), ('active', hover)],
              darkcolor=[('disabled', '#E2E8F0'), ('pressed', pressed), ('active', hover)])


def _navigation_skin(root, style):
    _navigation_density(style, False)
    style.map('TNotebook.Tab', background=[('selected', NAVY), ('active', '#DCE8F0')],
              foreground=[('disabled', '#64748B'), ('selected', WHITE), ('!selected', NAVY)],
              lightcolor=[('selected', NAVY), ('active', '#DCE8F0'), ('!selected', '#EDF2F7')],
              darkcolor=[('selected', NAVY), ('active', '#DCE8F0'), ('!selected', '#EDF2F7')],
              bordercolor=[('selected', NAVY), ('!selected', '#DDE5ED')],
              expand=[('selected', (0, 0, 0, 0))])


def _navigation_density(style, compact):
    padding = (3, 10) if compact else (5, 11)
    style.configure('TNotebook.Tab', padding=padding, font=(FONT, 9 if compact else 10, 'normal'),
                    background='#EDF2F7', foreground=NAVY, borderwidth=0)
    # Clam normally gives selected tabs a different padding: override that
    # state-specific default so active/inactive tabs stay on the same baseline.
    style.map('TNotebook.Tab', padding=[('selected', padding), ('!selected', padding)])

def apply_collective_theme(root):
    global FONT
    available = {name.casefold(): name for name in font.families(root=root)}
    FONT = next((available[name.casefold()] for name in (
        'Segoe UI', 'Aptos',
        'DejaVu Sans', 'Arial') if name.casefold() in available),
        font.nametofont('TkDefaultFont', root=root).actual('family'))
    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
        font.nametofont(name, root=root).configure(family=FONT, size=10)
    s = ttk.Style(root)
    if 'clam' in s.theme_names():
        s.theme_use('clam')
    s.configure('.', font=(FONT, 10), background=BG, foreground=TEXT,
                bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                troughcolor='#E2E8F0', focuscolor=ACCENT)
    s.configure('TFrame', background=BG)
    s.configure('TLabel', background=BG, foreground=TEXT, font=(FONT, 10))
    s.configure('Page.TLabel', font=(FONT, 17, 'bold'), foreground=NAVY)
    s.configure('Section.TLabel', font=(FONT, 12, 'bold'), foreground=NAVY)
    s.configure('TLabelframe', background=BG, bordercolor=BORDER, relief='solid', borderwidth=1)
    s.configure('TLabelframe.Label', background=BG, foreground=NAVY, font=(FONT, 11, 'bold'))
    s.configure('Header.TFrame', background=NAVY)
    s.configure('HeaderTitle.TLabel', background=NAVY, foreground=WHITE, font=(FONT, 19, 'bold'))
    s.configure('HeaderMeta.TLabel', background=NAVY, foreground='#DCE7F0', font=(FONT, 10))
    s.configure('Footer.TLabel', background='#E2E8F0', foreground=MUTED, font=(FONT, 9))
    s.configure('TNotebook', background=BG, bordercolor=BORDER, borderwidth=1,
                tabmargins=(0, 0, 0, 3))
    _navigation_skin(root, s)
    for name, normal, hover, pressed, fg, edge in (
        ('TButton', WHITE, '#EFF5F9', '#DDE8F0', NAVY, '#B8C8D7'),
        ('Accent.TButton', ACCENT, ACCENT_HOVER, '#05534D', WHITE, ACCENT),
        ('Danger.TButton', '#B4232D', '#991B25', '#7F1D1D', WHITE, '#B4232D'),
        ('WorkspaceActive.TButton', ACCENT, ACCENT_HOVER, '#05534D', WHITE, ACCENT),
        ('Workspace.TButton', '#E8EFF5', '#DCE8F0', '#CDDCE8', NAVY, '#D6E1EA'),
    ):
        _button_skin(root, s, name, normal, hover, pressed, fg, edge)
    for name in ('TEntry', 'TCombobox', 'TSpinbox'):
        s.configure(name, fieldbackground=WHITE, background=WHITE, foreground=TEXT,
                    bordercolor=BORDER, insertcolor=TEXT, padding=(5, 6),
                    selectbackground=ACCENT, selectforeground=WHITE)
        s.map(name, fieldbackground=[('disabled', '#E2E8F0'), ('readonly', WHITE)],
              foreground=[('disabled', '#64748B'), ('readonly', TEXT)],
              bordercolor=[('focus', ACCENT)])
    s.configure('TCheckbutton', background=BG, foreground=TEXT)
    s.configure('TRadiobutton', background=BG, foreground=TEXT)
    s.map('TCheckbutton', background=[('active', BG)], foreground=[('disabled', '#64748B')])
    s.map('TRadiobutton', background=[('active', BG)], foreground=[('disabled', '#64748B')])
    s.configure('Treeview', background=WHITE, fieldbackground=WHITE, foreground=TEXT,
                bordercolor=BORDER, rowheight=30, font=(FONT, 10))
    s.configure('Treeview.Heading', background=NAVY, foreground=WHITE,
                font=(FONT, 10, 'bold'), padding=(8, 8), bordercolor='#344D63', relief='flat')
    s.map('Treeview.Heading', background=[('active', '#2C485F'), ('pressed', '#2C485F')],
          foreground=[('active', WHITE), ('pressed', WHITE)])
    s.map('Treeview', background=[('selected', SELECTED)], foreground=[('selected', NAVY)])
    for name in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
        s.configure(name, background='#BCCBD8', troughcolor='#E2E8F0', bordercolor='#E2E8F0', arrowcolor=NAVY)
        s.map(name, background=[('active', '#94A3B8'), ('pressed', '#64748B')])
    # Solid native frames are much cheaper than large stretched PhotoImages.
    s.configure('Metric.TFrame', background=WHITE, bordercolor=BORDER,
                relief='solid', borderwidth=1)
    s.configure('DashboardPanel.TFrame', background=WHITE, bordercolor=BORDER,
                relief='solid', borderwidth=1)
    s.configure('DashboardPanel.TLabel', background=WHITE, foreground=TEXT, font=(FONT, 10))
    s.configure('DashboardPanelTitle.TLabel', background=WHITE, foreground=NAVY, font=(FONT, 12, 'bold'))
    s.configure('DashboardMuted.TLabel', background=BG, foreground=MUTED, font=(FONT, 10))
    s.configure('MetricScope.TLabel', background=WHITE, foreground=MUTED, font=(FONT, 9))
    s.configure('MetricTitle.TLabel', background=WHITE, foreground=MUTED, font=(FONT, 10))
    s.configure('MetricValue.TLabel', background=WHITE, foreground=NAVY, font=(FONT, 19, 'bold'))
    # Standard Tk widgets and combobox popup lists, scoped to this root.
    root.option_add('*TCombobox*Listbox.background', WHITE)
    root.option_add('*TCombobox*Listbox.foreground', TEXT)
    root.option_add('*TCombobox*Listbox.selectBackground', ACCENT)
    root.option_add('*TCombobox*Listbox.selectForeground', WHITE)
    root.option_add('*Listbox.background', WHITE)
    root.option_add('*Listbox.foreground', TEXT)
    root.option_add('*Listbox.selectBackground', ACCENT)
    root.option_add('*Listbox.selectForeground', WHITE)
    root.option_add('*Text.background', WHITE)
    root.option_add('*Text.foreground', TEXT)
    root.option_add('*Text.selectBackground', ACCENT)
    root.option_add('*Text.selectForeground', WHITE)
    root.option_add('*Toplevel.background', BG)
    return s


class CompactNotebook(ttk.Notebook):
    """Keep navigation captions readable; full module names remain in the page selector."""
    COMPACT_CAPTIONS = {'Distributors / Customers': 'Distributor/Customer', 'Sales & Payments': 'Sales'}
    CAPTIONS = {
        'Returns & Credit Notes': 'Returns', 'Incoming Stock': 'Stock In',
        'Collective Inventory': 'Inventory', 'Stock Adjustments': 'Adjustments',
        'Data Management (Locked)': 'Data (Locked)', 'Data Management': 'Data',
        'Dashboard Details': 'Details',
    }

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self._compact_size = None
        self._nav_images = {}
        self._tab_titles = {}
        self._nav_job = None
        self._nav_signature = None
        self._nav_font = None
        self._last_configure_width = None
        self.bind('<Configure>', self._queue_fit, add='+')
        self.bind('<Destroy>', self._cancel_fit, add='+')

    def _cancel_fit(self, event=None):
        if event is not None and event.widget is not self:
            return
        if self._nav_job is not None:
            self.after_cancel(self._nav_job)
            self._nav_job = None

    def _queue_fit(self, event=None):
        if event is not None:
            if event.width == self._last_configure_width:
                return
            self._last_configure_width = event.width
        # Wait for the resize burst to finish instead of reshaping every tab
        # on each Configure/idle cycle. No work on pure height changes.
        self._cancel_fit()
        self._nav_job = self.after(90, self._fit_captions)

    def _fit_captions(self):
        self._nav_job = None
        if self.cget("style") == "Shell.TNotebook":
            self.master.display_ui.sync()
            return
        tabs = self.tabs()
        width = self.winfo_width()
        if not tabs or width < 100:
            return
        style = ttk.Style(self)
        compact = width < 1180
        if compact != self._compact_size:
            self._compact_size = compact
            _navigation_density(style, compact)
        titles = [self._tab_titles[tab] for tab in tabs]
        captions = [self.COMPACT_CAPTIONS.get(title, title) if compact else title for title in titles]
        signature = (width, tuple(tabs), tuple(captions), compact)
        if signature == self._nav_signature:
            return
        self._nav_signature = signature
        font_spec = style.lookup('TNotebook.Tab','font')
        if self._nav_font is None or self._nav_font[0] != font_spec:
            self._nav_font = (font_spec, font.Font(root=self, font=font_spec))
        f = self._nav_font[1]
        minimum = [f.measure(caption) for caption in captions]
        # Transparent 1px-high images provide per-tab width; compound=center
        # overlays the native label without changing notebook selection behavior.
        pad = 6 if compact else 10
        budget = max(0, width - 8 - len(tabs)*pad)
        spare = max(0, budget - sum(minimum))
        extra, remainder = divmod(spare, len(tabs))
        # Equalize remaining space while keeping longer captions legible.
        sizes = [max(1, m + extra + int(i < remainder)) for i,m in enumerate(minimum)]
        images = {}
        for index, (tab, size) in enumerate(zip(tabs, sizes)):
            previous = self._nav_images.get(tab)
            if previous is None:
                image = tk.PhotoImage(master=self, width=size, height=1)
                super().tab(tab, text=captions[index], image=image, compound='center')
            else:
                image = previous
                if super().tab(tab, 'text') != captions[index]:
                    super().tab(tab, text=captions[index])
                if image.width() != size:
                    image.configure(width=size)
            images[tab] = image
        self._nav_images = images

    @classmethod
    def caption(cls, label):
        if label.startswith('Details · '):
            return 'Details'
        return cls.CAPTIONS.get(label, label)

    def add(self, child, **kwargs):
        if 'text' in kwargs:
            kwargs['text'] = self.caption(kwargs['text'])
        result = super().add(child, **kwargs)
        self._tab_titles[str(child)] = super().tab(child, 'text')
        self._queue_fit()
        return result

    def tab(self, tab_id, option=None, **kwargs):
        if 'text' in kwargs:
            kwargs['text'] = self.caption(kwargs['text'])
        result = super().tab(tab_id, option, **kwargs)
        if 'text' in kwargs:
            key = self.tabs()[self.index(tab_id)]
            self._tab_titles[key] = kwargs['text']
            self._queue_fit()
        return result
