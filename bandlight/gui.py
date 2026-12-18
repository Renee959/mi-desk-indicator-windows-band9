"""Local Tk control panel for the Windows Band 9 indicator."""
import json
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
import uuid
from tkinter import filedialog, messagebox, ttk

from .events import PYTHON, ROOT, RUNTIME, aggregate, enqueue, hook_config, sessions
from .wrist import overview

COLORS = {
    'working': ('工作中 · 黄', '#a4600a'),
    'attention': ('待审批 · 红', '#b43b39'),
    'idle': ('已结束 · 绿', '#28754d'),
}

class Panel:
    def __init__(self, root):
        self.root = root
        self.root.title('Codex 手环状态灯')
        self.root.geometry('760x665')
        self.root.minsize(680, 620)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.messages = queue.Queue()
        self.busy = False
        self.process = None
        self.runner = None
        self.child_pid = None
        self.external_pid = None
        self.closing = False
        self.address = tk.StringVar()
        self.log_zip = tk.StringVar()
        self.transport = tk.StringVar(value='spp')
        self.pairing = tk.StringVar(value='尚未检查')
        self.connection = tk.StringVar(value='服务未启动')
        self.summary = tk.StringVar(value='暂无会话状态')
        self.action = tk.StringVar(value='先扫描手环，选择小米运动健康日志 ZIP，然后验证认证。')
        self.mapping = {state: tk.StringVar() for state in COLORS}
        self.faces = {}
        self.setup_widgets()
        self.load_configuration()
        self.poll()

    def setup_widgets(self):
        root = self.root
        root.configure(bg='#f3f5f8')
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('TFrame', background='#f3f5f8')
        style.configure('TLabel', background='#f3f5f8', foreground='#243044', font=('Microsoft YaHei UI', 10))
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 21, 'bold'))
        style.configure('Section.TLabel', font=('Microsoft YaHei UI', 11, 'bold'))
        style.configure('TButton', padding=(8, 5))
        style.configure('Primary.TButton', background='#dce7ff', foreground='#153b83')
        panel = ttk.Frame(root, padding=(26, 20))
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        ttk.Label(panel, text='Codex 手环状态灯', style='Title.TLabel').grid(row=0, column=0, columnspan=4, sticky='w')
        ttk.Label(panel, text='Windows · 小米手环 9 标准版').grid(row=1, column=0, columnspan=4, sticky='w', pady=(1, 14))
        ttk.Separator(panel).grid(row=2, column=0, columnspan=4, sticky='ew', pady=(0, 12))
        ttk.Label(panel, text='手环地址').grid(row=3, column=0, sticky='w', padx=(0, 12))
        self.devices = ttk.Combobox(panel, textvariable=self.address)
        self.devices.grid(row=3, column=1, sticky='ew')
        self.devices.bind('<<ComboboxSelected>>', self.device_selected)
        ttk.Combobox(panel, textvariable=self.transport, values=('ble', 'spp'), state='readonly', width=6).grid(row=3, column=2, padx=8)
        self.scan = ttk.Button(panel, text='扫描手环', command=lambda: self.run('扫描手环', ['scan'], self.on_scan))
        self.scan.grid(row=3, column=3, sticky='ew')
        ttk.Label(panel, text='配对日志').grid(row=4, column=0, sticky='w')
        ttk.Entry(panel, textvariable=self.log_zip).grid(row=4, column=1, columnspan=2, sticky='ew', pady=8, padx=(0, 8))
        ttk.Button(panel, text='选择 ZIP', command=self.pick_log).grid(row=4, column=3, sticky='ew')
        buttons = ttk.Frame(panel)
        buttons.grid(row=5, column=0, columnspan=4, sticky='w', pady=(0, 8))
        self.pair = ttk.Button(buttons, text='请求 Windows 配对', command=lambda: self.pair_command('pair'))
        self.pair.pack(side='left', padx=(0, 6))
        self.check_pair = ttk.Button(buttons, text='检查配对', command=lambda: self.pair_command('pairing'))
        self.check_pair.pack(side='left', padx=(0, 6))
        ttk.Button(buttons, text='打开蓝牙设置', command=lambda: os.startfile('ms-settings:bluetooth')).pack(side='left')
        ttk.Label(panel, textvariable=self.pairing, wraplength=620).grid(row=6, column=0, columnspan=4, sticky='w')
        ttk.Separator(panel).grid(row=7, column=0, columnspan=4, sticky='ew', pady=12)
        ttk.Label(panel, text='表盘与 Codex 状态', style='Section.TLabel').grid(row=8, column=0, columnspan=2, sticky='w')
        self.probe = ttk.Button(panel, text='验证认证并读取表盘', style='Primary.TButton', command=self.probe_band)
        self.probe.grid(row=8, column=2, columnspan=2, sticky='e')
        self.selectors = {}
        for row, (state, (label, color)) in enumerate(COLORS.items(), start=9):
            ttk.Label(panel, text=label, foreground=color).grid(row=row, column=0, sticky='w')
            select = ttk.Combobox(panel, state='readonly', textvariable=self.mapping[state])
            select.grid(row=row, column=1, columnspan=3, sticky='ew', pady=(5, 0))
            self.selectors[state] = select
        controls = ttk.Frame(panel)
        controls.grid(row=12, column=0, columnspan=4, sticky='w', pady=(12, 9))
        self.test = ttk.Button(controls, text='验证三色切换', command=lambda: self.save_map(test=True))
        self.test.pack(side='left', padx=(0, 8))
        self.install = ttk.Button(controls, text='安装三色表盘', command=self.install_faces)
        self.install.pack(side='left', padx=(0, 8))
        self.start = ttk.Button(controls, text='启动状态灯', style='Primary.TButton', command=lambda: self.save_map(test=False))
        self.start.pack(side='left', padx=(0, 8))
        self.stop = ttk.Button(controls, text='停止', command=self.stop_service)
        self.stop.pack(side='left', padx=(0, 8))
        ttk.Button(controls, text='复制 Codex Hooks', command=self.copy_hooks).pack(side='left')
        ttk.Label(panel, textvariable=self.connection, style='Section.TLabel', wraplength=620).grid(row=13, column=0, columnspan=4, sticky='w')
        quick = ttk.Frame(panel)
        quick.grid(row=14, column=0, columnspan=4, sticky='ew', pady=(5, 4))
        ttk.Button(quick, text='测试腕上提醒', command=self.test_alert).pack(side='right', padx=(8,0))
        ttk.Button(quick, text='发送会话总览', command=self.send_overview).pack(side='right')
        ttk.Label(quick, textvariable=self.summary).pack(side='left')
        ttk.Label(panel, textvariable=self.action, wraplength=620).grid(row=15, column=0, columnspan=4, sticky='w', pady=(5, 8))
        self.notes = tk.Text(panel, height=5, relief='flat', padx=9, pady=6, bg='#fff', fg='#28374d',
                             wrap='word', font=('Microsoft YaHei UI', 10), state='disabled')
        self.notes.grid(row=16, column=0, columnspan=4, sticky='nsew')
        panel.rowconfigure(16, weight=1)

    def test_alert(self):
        enqueue('test','收到这条消息即表示手环通知已连接')
        self.action.set('提醒已排队，请观察手环提示和振动。')

    def send_overview(self):
        enqueue('overview',overview(aggregate(sessions())[1]))
        self.action.set('已排队发送会话总览。')

    def load_configuration(self):
        try:
            data = json.loads((RUNTIME/'config.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        self.address.set(data.get('address', ''))
        self.log_zip.set(data.get('log_zip', ''))
        self.transport.set(data.get('transport', 'spp'))

    def device_selected(self, _):
        self.address.set(self.address.get().split('  ', 1)[0])
        self.reset_faces()

    def reset_faces(self):
        self.faces = {}
        for state, select in self.selectors.items():
            self.mapping[state].set('')
            select.configure(values=())

    def pick_log(self):
        path = filedialog.askopenfilename(title='选择小米运动健康日志', filetypes=[('ZIP', '*.zip')])
        if path:
            self.log_zip.set(path)

    def copy_hooks(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(json.dumps(hook_config(), ensure_ascii=False, indent=2))
        self.action.set('Hook 配置已复制。合并到 Codex hooks.json 后，在 Codex CLI 中运行 /hooks 审核并信任。')

    def pair_command(self, name):
        address = self.address.get().strip()
        label = '请求配对，若 Windows 或手环提示，请确认' if name == 'pair' else '检查 Windows 配对'
        self.run(label, [name, '--address', address], self.on_pairing)

    def on_pairing(self, result):
        states = json.loads(result)
        parts = []
        for key, label in [('ble', 'BLE'), ('spp', '经典蓝牙')]:
            state = states.get(key, {})
            text = state.get('result') or ('已配对' if state.get('paired') else '未配对' if state.get('known') else '系统未找到')
            if state.get('connected'):
                text += '，当前连接'
            if state.get('error'):
                text += '，' + state['error']
            parts.append(f'{label} {text}')
        self.pairing.set(' · '.join(parts))

    def on_scan(self, result):
        devices = json.loads(result)
        self.devices.configure(values=[f"{d['address']}  {d['name']}" for d in devices])
        if len(devices) == 1:
            self.address.set(devices[0]['address'])
        if not devices:
            self.action.set('暂未收到广播。点亮手环，或用已知地址直接验证认证。')

    def probe_band(self):
        self.reset_faces()
        self.connection.set('正在验证手环认证')
        args = ['init', '--address', self.address.get().strip(), '--log-zip', self.log_zip.get().strip(),
                '--transport', self.transport.get()]
        self.run('验证手环应用层认证', args, self.on_probe, then=['probe'])

    def install_faces(self):
        args = ['init', '--address', self.address.get().strip(), '--log-zip', self.log_zip.get().strip(),
                '--transport', 'spp']
        self.transport.set('spp')
        self.run('安装三色表盘', args, lambda _: self.root.after(50, self.probe_band), then=['install-faces'])

    def on_probe(self, result):
        data = json.loads(result)
        self.authenticated = (self.address.get().strip().upper(), self.log_zip.get().strip(), self.transport.get())
        self.connection.set(f"认证成功 · {data['model']} · 固件 {data['firmware']} · 电量 {data['battery']}%")
        self.faces = {f"{face['id']}  {face['name']}": face['id'] for face in data['watchfaces']}
        saved = json.loads((RUNTIME/'config.json').read_text(encoding='utf-8')).get('faces', {})
        for state, select in self.selectors.items():
            select.configure(values=list(self.faces))
            self.mapping[state].set(next((name for name, face in self.faces.items() if face == saved.get(state)), ''))

    def save_map(self, *, test):
        current = (self.address.get().strip().upper(), self.log_zip.get().strip(), self.transport.get())
        if getattr(self, 'authenticated', None) != current:
            self.action.set('请使用当前设备、日志和连接方式重新验证认证。')
            return
        args = ['map']
        mapped = []
        for state, selected in self.mapping.items():
            if selected.get() not in self.faces:
                self.action.set('请分别选择黄、红、绿表盘。')
                return
            face = self.faces[selected.get()]
            args.extend(['--'+state, face])
            mapped.append(face)
        if len(set(mapped)) != 3:
            self.action.set('请选择三张不同的表盘。')
            return
        if test:
            self.run('验证三色切换，请观察手环屏幕', args, then=['test'])
        else:
            self.run('保存表盘映射', args, self.start_service)

    def run(self, label, args, callback=None, *, then=None):
        if self.busy or self.service_running():
            return
        self.action.set(label+'…')
        self.busy = True
        def worker():
            results = []
            ok = True
            try:
                for step in [args] + ([then] if then else []):
                    process = subprocess.run([str(PYTHON), '-X', 'utf8', '-m', 'bandlight', *step],
                                             cwd=ROOT, capture_output=True, encoding='utf-8', errors='replace',
                                             timeout=100, creationflags=subprocess.CREATE_NO_WINDOW)
                    results.append(process.stdout.strip())
                    if process.returncode:
                        results.append(process.stderr.strip())
                        ok = False
                        break
            except (OSError, subprocess.TimeoutExpired) as error:
                ok = False
                results.append(str(error))
            self.messages.put((label, ok, results, callback))
        threading.Thread(target=worker, daemon=True).start()
        self.update_buttons()

    def service_running(self):
        return self.own_service_running() or self.external_pid is not None

    def own_service_running(self):
        return self.process is not None and self.process.poll() is None

    def start_service(self, _):
        RUNTIME.mkdir(parents=True, exist_ok=True)
        self.runner = uuid.uuid4().hex
        self.child_pid = None
        environment = dict(os.environ, BANDLIGHT_RUNNER_ID=self.runner)
        with (RUNTIME/'service.log').open('ab') as log:
            self.process = subprocess.Popen([str(PYTHON),'-X','utf8','-m','bandlight','run'],
                                            cwd=ROOT, stdout=log, stderr=log,
                                            creationflags=subprocess.CREATE_NO_WINDOW, env=environment)
        self.connection.set('正在启动状态灯服务')

    def stop_service(self):
        pid = self.child_pid if self.own_service_running() else self.external_pid
        if pid is not None:
            (RUNTIME/f'stop-{pid}').touch()
            self.action.set('正在停止并释放蓝牙连接…')

    def update_buttons(self):
        working = self.busy or self.service_running()
        for button in (self.scan, self.pair, self.check_pair, self.probe, self.test, self.install, self.start):
            button.configure(state='disabled' if working else 'normal')
        self.stop.configure(state='normal' if self.child_pid or self.external_pid else 'disabled')

    def poll(self):
        try:
            label, ok, results, callback = self.messages.get_nowait()
            self.busy = False
            self.action.set(label + ('完成' if ok else '失败，详情见下方'))
            if ok and callback:
                try:
                    callback(results[-1])
                except (OSError, ValueError, KeyError) as error:
                    self.action.set(f'无法处理结果：{error}')
            self.notes.configure(state='normal')
            self.notes.delete('1.0', 'end')
            self.notes.insert('1.0', '\n'.join(filter(None, results)))
            self.notes.configure(state='disabled')
        except queue.Empty:
            pass
        previous_external = self.external_pid
        self.external_pid = None
        try:
            status = json.loads((RUNTIME/'status.json').read_text(encoding='utf-8'))
            owned = self.process is not None and status.get('runner') == self.runner
            self.child_pid = status['pid'] if owned and self.own_service_running() else None
            external = not owned and status['connection'] != 'stopped' and time.time() - status['updatedAt'] < 55
            if external:
                self.external_pid = status['pid']
            if owned or external or previous_external == status['pid']:
                self.show_status(status)
        except (OSError, ValueError, KeyError):
            if self.process is not None and not self.own_service_running():
                self.connection.set('服务已退出，详情见 runtime/service.log')
        self.update_buttons()
        if not self.closing:
            self.root.after(300, self.poll)

    def show_status(self, status):
        connection = {'connecting':'连接中', 'connected':'手环已认证', 'disconnected':'已断开，等待重连',
                      'stopped':'服务已停止'}.get(status['connection'], '状态未知')
        expected = COLORS.get(status.get('desired'), ('—',))[0]
        confirmed = COLORS.get(status.get('applied'), ('—',))[0]
        self.connection.set(f'{connection}  /  目标 {expected}  /  手环已确认 {confirmed}')
        self.summary.set(overview(status.get('counts',{'working':0,'attention':0,'idle':0,'failed':0})))
        if status.get('error'):
            self.action.set(status['error'])
        elif status.get('notification_error'):
            self.action.set(status['notification_error'])
        elif status.get('muted'):
            self.action.set('腕上自动提醒已暂停。手环音乐页点播放可恢复。')
        elif status.get('last_control'):
            self.action.set(status['last_control'])
        elif status['connection'] == 'connected':
            self.action.set('服务正在接收 Codex Hooks 事件。')

    def close(self):
        if self.busy:
            messagebox.showinfo('操作进行中', '请等当前操作结束后关闭窗口。')
            return
        if not self.own_service_running():
            self.root.destroy()
            return
        self.closing = True
        self.stop_service()
        deadline = time.monotonic()+25
        def finish():
            if self.own_service_running() and time.monotonic() < deadline:
                if not self.child_pid:
                    try:
                        status = json.loads((RUNTIME/'status.json').read_text(encoding='utf-8'))
                        if status.get('runner') == self.runner:
                            self.child_pid = status['pid']
                            self.stop_service()
                    except (OSError, ValueError, KeyError):
                        pass
                self.root.after(200, finish)
            else:
                if self.own_service_running():
                    self.process.terminate()
                self.root.destroy()
        finish()

def main():
    root = tk.Tk()
    Panel(root)
    root.mainloop()
