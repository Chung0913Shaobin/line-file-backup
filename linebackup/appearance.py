"""Presentation for the desktop app; no account, network or backup operations."""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText


class BackgroundView:
    BG = '#f3f6f5'
    INK = '#18372f'
    GREEN = '#12845b'
    MUTED = '#778b82'
    LINE = '#e1e9e5'

    def _style(self):
        families = set(tkfont.families(self))
        self.ui_font = next((f for f in ('Microsoft JhengHei UI','Noto Sans CJK TC','Segoe UI')
                             if f in families),'TkDefaultFont')
        font = self.ui_font
        # A wildcard Font option overrides ttk's heading/button typography.
        # Configure named defaults instead so each style keeps its own size.
        tkfont.nametofont('TkDefaultFont').configure(family=font,size=10)
        self.option_add('*selectBackground','#d7efe3')
        self.option_add('*selectForeground',self.INK)
        self.configure(bg=self.BG)
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('.',font=(font,10),background=self.BG,foreground=self.INK,
                        bordercolor=self.LINE,lightcolor=self.LINE,darkcolor=self.LINE)
        style.configure('TFrame',background=self.BG)
        style.configure('Card.TFrame',background='white',borderwidth=1,relief='solid')
        style.configure('White.TFrame',background='white')
        style.configure('TLabel',background=self.BG,foreground=self.INK)
        style.configure('Title.TLabel',font=(font,23,'bold'))
        style.configure('Sub.TLabel',foreground=self.MUTED)
        style.configure('Card.TLabel',background='white')
        style.configure('CardTitle.TLabel',background='white',font=(font,11,'bold'))
        style.configure('CardSub.TLabel',background='white',foreground=self.MUTED,font=(font,9))
        style.configure('Metric.TLabel',background='white',font=(font,17,'bold'))
        style.configure('BadgeIdle.TLabel',background='#e6ece9',foreground='#526c60',padding=(13,6))
        style.configure('BadgeActive.TLabel',background='#daf3e5',foreground='#087346',padding=(13,6))
        style.configure('BadgeBusy.TLabel',background='#e4effb',foreground='#32678e',padding=(13,6))
        style.configure('BadgeWarn.TLabel',background='#fff0ce',foreground='#906418',padding=(13,6))
        style.configure('TButton',background='white',foreground=self.INK,borderwidth=1,
                        padding=(13,8),focusthickness=0,font=(font,10))
        style.map('TButton',background=[('disabled','#f0f4f2'),('pressed','#dfece5'),('active','#eef5f1')],
                  foreground=[('disabled','#a0afa6')],bordercolor=[('active','#adcbbc')])
        style.configure('Go.TButton',background=self.GREEN,foreground='white',borderwidth=0,
                        padding=(21,10),font=(font,10,'bold'))
        style.map('Go.TButton',background=[('disabled','#bcd4c7'),('pressed','#09673f'),('active','#0b744b')],
                  foreground=[('disabled','#f8fbf9'),('!disabled','white')])
        style.configure('Quiet.TButton',background='white',foreground='#61786b',borderwidth=0,padding=(9,5),font=(font,9))
        style.configure('TEntry',fieldbackground='#fafcfb',padding=(10,8),borderwidth=1,
                        insertcolor=self.INK)
        style.map('TEntry',bordercolor=[('focus',self.GREEN)],fieldbackground=[('disabled','#eef3f0')])
        style.configure('TSpinbox',fieldbackground='#fafcfb',padding=(7,6),arrowsize=13)
        style.configure('TCheckbutton',background='white',padding=(0,5))
        style.map('TCheckbutton',background=[('active','white')],foreground=[('disabled','#a0afa6')],
                  indicatorbackground=[('selected',self.GREEN),('!selected','white')],
                  indicatorforeground=[('selected','white')])
        line_height = tkfont.Font(self,family=font,size=10).metrics('linespace')
        style.configure('Treeview',background='white',fieldbackground='white',foreground=self.INK,
                        rowheight=line_height+16,borderwidth=0,relief='flat',font=(font,10))
        style.map('Treeview',background=[('selected','#d8efe3')],foreground=[('selected','#0e6140')])
        style.configure('Treeview.Heading',background='#f1f6f3',foreground='#667d70',
                        padding=(9,10),font=(font,9,'bold'),borderwidth=0,relief='flat')
        style.map('Treeview.Heading',background=[('active','#e8f1eb')])
        style.configure('TNotebook',background=self.BG,borderwidth=0,tabmargins=(0,0,0,10))
        style.configure('TNotebook.Tab',background=self.BG,foreground='#778a80',
                        padding=(22,8),font=(font,10,'bold'),borderwidth=0)
        style.map('TNotebook.Tab',background=[('selected','white'),('active','#e8efeb')],
                  foreground=[('selected','#11764e')])
        style.configure('Vertical.TScrollbar',background='#d5e1d9',troughcolor='white',
                        borderwidth=0,arrowsize=11)
        style.configure('Horizontal.TScrollbar',background='#d5e1d9',troughcolor='white',
                        borderwidth=0,arrowsize=11)
        width,height = min(1200,self.winfo_screenwidth()-60),min(900,self.winfo_screenheight()-80)
        self.minsize(min(1000,width),min(700,height))
        self.geometry(f'{width}x{height}+{max(0,(self.winfo_screenwidth()-width)//2)}+'
                      f'{max(0,(self.winfo_screenheight()-height)//2)}')

    def _card(self,parent,**grid):
        card = ttk.Frame(parent,style='Card.TFrame',padding=14)
        card.grid(**grid)
        return card

    def _table(self,parent,columns,headings,height=6):
        frame = ttk.Frame(parent,style='White.TFrame')
        frame.columnconfigure(0,weight=1)
        frame.rowconfigure(0,weight=1)
        tree = ttk.Treeview(frame,columns=columns,show='headings',height=height)
        for column,label,width,stretch in headings:
            tree.heading(column,text=label,anchor='w' if column!='on' else 'center')
            tree.column(column,width=width,minwidth=55,stretch=stretch,
                        anchor='center' if column=='on' else 'w')
        tree.grid(row=0,column=0,sticky='nsew')
        ys = ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        ys.grid(row=0,column=1,sticky='ns')
        xs = ttk.Scrollbar(frame,orient='horizontal',command=tree.xview)
        xs.grid(row=1,column=0,sticky='ew')
        tree.configure(yscrollcommand=ys.set,xscrollcommand=xs.set)
        tree.tag_configure('even',background='#fbfdfc')
        tree.tag_configure('checked',background='#edf8f1',foreground='#146746')
        return frame,tree,ys,xs

    def _layout(self):
        self.setup_controls = []
        outer = ttk.Frame(self,padding=(24,19,24,18))
        outer.pack(fill='both',expand=True)
        outer.columnconfigure(0,weight=1)
        outer.rowconfigure(2,weight=1)
        header = ttk.Frame(outer)
        header.grid(row=0,column=0,sticky='ew',pady=(0,12))
        logo = tk.Canvas(header,width=48,height=48,bg=self.BG,highlightthickness=0)
        logo.pack(side='left',padx=(0,13))
        logo.create_rectangle(1,1,47,47,fill='#0c7851',outline='')
        logo.create_line(16,12,29,12,35,18,35,36,14,36,14,12,fill='white',width=2)
        logo.create_line(29,12,29,19,35,19,fill='white',width=2)
        logo.create_line(23,22,23,30,19,26,23,30,27,26,fill='white',width=2)
        titles = ttk.Frame(header)
        titles.pack(side='left')
        ttk.Label(titles,text='LINE 檔案備份',style='Title.TLabel').pack(anchor='w')
        ttk.Label(titles,text='把檔案收好，專心做你的事。',style='Sub.TLabel').pack(anchor='w',pady=(2,0))
        self.badge_label = ttk.Label(header,textvariable=self.badge_var,style='BadgeIdle.TLabel')
        self.badge_label.pack(side='right',anchor='n',pady=(12,0))
        self.badge_var.trace_add('write',self._refresh_badge)

        metrics = ttk.Frame(outer)
        metrics.grid(row=1,column=0,sticky='ew',pady=(0,12))
        self.overview = metrics
        self.selected_count_var = tk.StringVar(value='0 個')
        self.success_count_var = tk.StringVar(value='0 份')
        for label,variable in (('已選聊天室',self.selected_count_var),('最近紀錄已備份',self.success_count_var)):
            ttk.Label(metrics,text=label,style='Sub.TLabel',font=(self.ui_font,9)).pack(side='left',padx=(0,8))
            ttk.Label(metrics,textvariable=variable,font=(self.ui_font,10,'bold')).pack(side='left',padx=(0,24))
        ttk.Label(metrics,text='依日期自動整理',style='Sub.TLabel',font=(self.ui_font,9)).pack(side='right')

        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=2,column=0,sticky='nsew')
        self.setup_page = setup = ttk.Frame(self.notebook)
        self.history_page = history = ttk.Frame(self.notebook)
        self.connection_page = connection = ttk.Frame(self.notebook)
        for page,label in ((setup,'備份設定'),(history,'備份紀錄'),(connection,'登入與連線')):
            self.notebook.add(page,text=label)
        setup.columnconfigure(0,weight=1)
        setup.columnconfigure(1,weight=0,minsize=280)
        setup.rowconfigure(1,weight=1)
        self.account_var = tk.StringVar(value='尚未連接備份服務')

        destination = self._card(setup,row=0,column=0,sticky='ew',padx=(0,12),pady=(0,12))
        destination_heading = ttk.Frame(destination,style='White.TFrame')
        destination_heading.pack(fill='x')
        ttk.Label(destination_heading,text='備份位置',style='CardTitle.TLabel').pack(side='left')
        ttk.Label(destination_heading,text='日期 ／ 聊天室 ／ 檔名',style='CardSub.TLabel').pack(side='right')
        row = ttk.Frame(destination,style='White.TFrame')
        row.pack(fill='x',pady=(8,0))
        self.path_entry = ttk.Entry(row,textvariable=self.root_var)
        self.path_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        browse = ttk.Button(row,text='選擇資料夾',command=self._browse)
        browse.pack(side='right')
        self.setup_controls.append(browse)

        chat_card = self._card(setup,row=1,column=0,sticky='nsew',padx=(0,12))
        chat_card.columnconfigure(0,weight=1)
        chat_card.rowconfigure(2,weight=1)
        row = ttk.Frame(chat_card,style='White.TFrame')
        row.grid(row=0,column=0,sticky='ew')
        ttk.Label(row,text='要備份哪些聊天室？',style='CardTitle.TLabel').pack(side='left')
        self.chats_button = ttk.Button(row,text='讀取聊天室',command=self._scan_chats)
        self.chats_button.pack(side='right')
        self.search_var = tk.StringVar()
        row = ttk.Frame(chat_card,style='White.TFrame')
        row.grid(row=1,column=0,sticky='ew',pady=(10,10))
        ttk.Label(row,text='搜尋',style='CardSub.TLabel').pack(side='left',padx=(0,8))
        self.search_entry = ttk.Entry(row,textvariable=self.search_var)
        self.search_entry.pack(side='left',fill='x',expand=True)
        self.chat_selection_var = tk.StringVar()
        ttk.Label(row,textvariable=self.chat_selection_var,style='CardSub.TLabel').pack(side='right',padx=(10,0))
        table,self.chat_tree,self.chat_y_scroll,self.chat_x_scroll = self._table(chat_card,('on','name','id'),
            [('on','備份',62,False),('name','聊天室名稱',235,True),('id','聊天室 ID',350,False)],height=4)
        table.grid(row=2,column=0,sticky='nsew')
        self.chat_empty = ttk.Label(self.chat_tree,text='還沒有聊天室\n登入後，按「讀取聊天室」載入清單。',
                                    justify='center',style='CardSub.TLabel')
        self.chat_tree.bind('<ButtonRelease-1>',self._toggle_chat)
        self.chat_tree.bind('<space>',self._toggle_chat_keyboard)
        self.search_var.trace_add('write',lambda *_:self._render_chats())
        row = ttk.Frame(chat_card,style='White.TFrame')
        row.grid(row=3,column=0,sticky='ew',pady=(10,0))
        for text,action in (('全部勾選',lambda:self._select_all(True)),('全部取消',lambda:self._select_all(False)),
                             ('手動加入 ID',self._add_chat)):
            button = ttk.Button(row,text=text,command=action,style='Quiet.TButton')
            button.pack(side='left',padx=(0,8))
            self.setup_controls.append(button)

        sidebar = ttk.Frame(setup)
        sidebar.grid(row=0,column=1,rowspan=2,sticky='nsew')
        sidebar.columnconfigure(0,weight=1)
        account = self._card(sidebar,row=0,column=0,sticky='ew',pady=(0,12))
        ttk.Label(account,text='LINE 帳號',style='CardTitle.TLabel').pack(anchor='w')
        ttk.Label(account,textvariable=self.account_var,wraplength=238,style='CardSub.TLabel').pack(anchor='w',pady=(7,10))
        self.login_button = ttk.Button(account,text='登入備份服務',command=lambda:self._task('login'))
        self.login_button.pack(fill='x')
        prefs = self._card(sidebar,row=1,column=0,sticky='ew',pady=(0,12))
        ttk.Label(prefs,text='自動備份選項',style='CardTitle.TLabel').pack(anchor='w',pady=(0,8))
        row = ttk.Frame(prefs,style='White.TFrame')
        row.pack(fill='x',pady=(0,7))
        ttk.Label(row,text='每',style='CardSub.TLabel').pack(side='left')
        self.poll_entry = ttk.Spinbox(row,from_=2,to=300,width=5,textvariable=self.poll_var)
        self.poll_entry.pack(side='left',padx=8)
        ttk.Label(row,text='秒檢查新檔案',style='CardSub.TLabel').pack(side='left')
        self.auto_start_var = tk.BooleanVar(value=self.settings.auto_start)
        for text,variable in (('備份完成時通知我',self.notify_var),('也備份近期已存在的檔案',self.existing_var),
                              ('下次開啟時自動開始',self.auto_start_var)):
            button = ttk.Checkbutton(prefs,text=text,variable=variable)
            button.pack(anchor='w',fill='x')
            self.setup_controls.append(button)
        ttk.Label(prefs,text='限近期訊息，非全部歷史。',style='CardSub.TLabel').pack(anchor='w',pady=(5,0))

        history.columnconfigure(0,weight=1)
        history.rowconfigure(0,weight=1)
        history_card = self._card(history,row=0,column=0,sticky='nsew')
        history_card.columnconfigure(0,weight=1)
        history_card.rowconfigure(1,weight=1)
        row = ttk.Frame(history_card,style='White.TFrame')
        row.grid(row=0,column=0,sticky='ew',pady=(0,12))
        ttk.Label(row,text='每一份檔案，都有紀錄',style='CardTitle.TLabel').pack(side='left')
        ttk.Button(row,text='匯出備份紀錄',command=self._export_history).pack(side='right')
        table,self.history_tree,_,_ = self._table(history_card,('status','chat','name','path'),
            [('status','狀態',90,False),('chat','聊天室',160,False),('name','檔案名稱',260,False),
             ('path','備份位置 / 原因',450,True)],height=7)
        table.grid(row=1,column=0,sticky='nsew')
        self.history_empty = ttk.Label(self.history_tree,text='尚無備份紀錄\n完成第一份備份後，會在這裡顯示檔名與位置。',
                                      justify='center',style='CardSub.TLabel')
        self.history_tree.bind('<Double-1>',self._open_record_folder)
        for tag,bg,fg in (('success','#f0f9f3','#15744d'),('failed','#fff8eb','#9b681a'),
                          ('downloading','#eef5fd','#397498'),('ignored','#fafbfa','#849389')):
            self.history_tree.tag_configure(tag,background=bg,foreground=fg)
        ttk.Label(history_card,text='顯示最近 200 筆。雙擊「已備份」紀錄可開啟所在資料夾。',
                  style='CardSub.TLabel').grid(row=2,column=0,sticky='w',pady=(11,0))

        connection.columnconfigure(0,weight=1)
        connection.rowconfigure(1,weight=1)
        connect_card = self._card(connection,row=0,column=0,sticky='ew',pady=(0,12))
        ttk.Label(connect_card,text='連接你的 LINE 帳號',style='CardTitle.TLabel').pack(anchor='w')
        ttk.Label(connect_card,text='首次使用手機掃碼登入；登入有效期間會記住連線。',style='CardSub.TLabel').pack(anchor='w',pady=(7,12))
        row = ttk.Frame(connect_card,style='White.TFrame')
        row.pack(fill='x')
        for text,action in (('掃碼登入',lambda:self._task('login')),('檢查背景連線',lambda:self._task('probe')),
                             ('匯出連線診斷',self._export_diagnostic)):
            button = ttk.Button(row,text=text,command=action)
            button.pack(side='left',padx=(0,8))
            self.setup_controls.append(button)
        ttk.Label(connect_card,text='非官方個人帳號連線，可能受 LINE 更新或登入限制影響。',
                  style='CardSub.TLabel').pack(anchor='w',pady=(12,0))
        diagnostic = self._card(connection,row=1,column=0,sticky='nsew')
        ttk.Label(diagnostic,text='連線狀態與診斷',style='CardTitle.TLabel').pack(anchor='w',pady=(0,10))
        self.diagnostic_text = ScrolledText(diagnostic,height=5,wrap='word',relief='flat',bg='#f7faf8',
                                            fg='#526e5d',padx=14,pady=12,font=(self.ui_font,10))
        self.diagnostic_text.pack(fill='both',expand=True)
        self._diagnostic('首次使用請掃碼登入，再讀取聊天室。\n\n已登入者可按「檢查背景連線」確認狀態。\n登入憑證受 Windows 保護，不包含在匯出的診斷中。')

        footer = self._card(outer,row=3,column=0,sticky='ew',pady=(16,0))
        footer.configure(padding=(16,12))
        row = ttk.Frame(footer,style='White.TFrame')
        row.pack(fill='x')
        self.start_button = ttk.Button(row,text='開始背景備份',style='Go.TButton',command=self._start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(row,text='停止',command=self._stop,state='disabled')
        self.stop_button.pack(side='left',padx=(8,0))
        ttk.Button(row,text='開啟備份資料夾',command=self._open_root).pack(side='right')
        ttk.Button(row,text='最小化',command=self.iconify,style='Quiet.TButton').pack(side='right',padx=8)
        self.status_label = ttk.Label(footer,textvariable=self.status_var,style='CardSub.TLabel',wraplength=1000)
        self.status_label.pack(anchor='w',pady=(8,0))
        activity_row = ttk.Frame(outer)
        activity_row.grid(row=4,column=0,sticky='ew',pady=(11,0))
        self.activity_row = activity_row
        ttk.Label(activity_row,text='最近活動',style='Sub.TLabel',font=(self.ui_font,9,'bold')).pack(side='left')
        from . import __version__
        ttk.Label(activity_row,text=f'v{__version__}',style='Sub.TLabel',font=(self.ui_font,9)).pack(side='right')
        self.activity = tk.Text(outer,height=2,wrap='word',bg=self.BG,fg='#7b8e83',relief='flat',
                                padx=0,pady=4,font=(self.ui_font,9),highlightthickness=0)
        self.activity.grid(row=5,column=0,sticky='ew')
        self.activity.configure(state='disabled')
        self._compact = None
        self.bind('<Configure>',self._responsive_layout,add='+')

    def _responsive_layout(self,event):
        if event.widget is not self:
            return
        self.status_label.configure(wraplength=max(300,self.winfo_width()-88))
        # Keep the editable controls and table usable at smaller sizes / larger
        # fonts. The full log remains recorded while its preview is collapsed.
        threshold = 800 * float(self.tk.call('tk','scaling')) / (96/72)
        compact = self.winfo_height() < threshold
        if compact == self._compact:
            return
        self._compact = compact
        for widget in (self.overview,self.activity_row,self.activity):
            widget.grid_remove() if compact else widget.grid()

    def _refresh_badge(self,*_):
        text = self.badge_var.get()
        tone = ('Warn' if '紀錄' in text else 'Active' if '接收' in text else 'Busy' if '連線' in text else 'Idle')
        self.badge_label.configure(style=f'Badge{tone}.TLabel')

    def _render_chats(self):
        position = self.chat_tree.yview()[0]
        selected = self.chat_tree.selection()
        self.chat_tree.delete(*self.chat_tree.get_children())
        query = self.search_var.get().strip().casefold()
        visible = 0
        for index,chat in enumerate(self.chats):
            if query and query not in (chat.name+' '+chat.automation_id).casefold():
                continue
            checked = chat.key in self.checked
            self.chat_tree.insert('','end',iid=str(index),values=('✓' if checked else '○',chat.name,
                chat.automation_id or '請重新讀取聊天室'),tags=('checked' if checked else 'even' if visible%2==0 else 'odd',))
            visible += 1
        self.selected_count_var.set(f'{len(self.checked)} 個')
        self.chat_selection_var.set(f'已選 {len(self.checked)} / 共 {len(self.chats)}')
        if visible:
            self.chat_empty.place_forget()
        else:
            self.chat_empty.configure(text='找不到符合的聊天室\n試試其他名稱或 ID。' if query else
                                      '還沒有聊天室\n登入後，按「讀取聊天室」載入清單。')
            self.chat_empty.place(relx=.5,rely=.55,anchor='center')
        for iid in selected:
            if self.chat_tree.exists(iid):
                self.chat_tree.selection_set(iid)
        self.chat_tree.yview_moveto(position)

    def _toggle_chat_keyboard(self,event):
        if not self.busy:
            for iid in self.chat_tree.selection():
                key = self.chats[int(iid)].key
                self.checked.discard(key) if key in self.checked else self.checked.add(key)
            self._render_chats()
        return 'break'

    def _render_history(self,rows):
        super()._render_history(rows)
        for iid,row in zip(self.history_tree.get_children(),rows):
            self.history_tree.item(iid,tags=(row['status'],))
        self.success_count_var.set(f'{sum(r["status"]=="success" for r in rows)} 份')
        if rows:
            self.history_empty.place_forget()
        else:
            self.history_empty.place(relx=.5,rely=.5,anchor='center')
