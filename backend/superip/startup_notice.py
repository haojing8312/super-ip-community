"""Early startup feedback in a separate process, never a Tk worker thread."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


class StartupNotice:
    def __init__(self, title):
        self.title = title
        self.process = None
        self.folder = None

    def start(self):
        # Tests may emulate frozen mode with python.exe; never launch that as an app.
        if getattr(sys, 'frozen', False) and Path(sys.executable).name.lower() != 'superipworkbench.exe':
            return self
        self.folder = Path(tempfile.mkdtemp(prefix='superip-startup-'))
        self.update('正在启动工作台，请稍候。可以最小化此窗口。')
        command = ([sys.executable, '--startup-notice'] if getattr(sys, 'frozen', False)
                   else [sys.executable, '-m', 'superip.startup_notice'])
        try:
            self.process = subprocess.Popen([*command, str(self.folder)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == 'nt' else 0)
        except OSError:
            self.close()
        return self

    def update(self, message):
        if self.folder:
            try:
                temporary = self.folder / 'state.tmp'
                temporary.write_text(json.dumps({'title':self.title,'message':message}),encoding='utf-8')
                os.replace(temporary, self.folder/'state.json')
            except OSError:
                pass

    def close(self):
        if not self.folder:
            return
        try:
            (self.folder/'closed').touch()
            if self.process:
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.terminate()  # Only this owned UI helper, never the service.
                    self.process.wait(timeout=3)
            for name in ('closed','state.json','state.tmp'):
                (self.folder/name).unlink(missing_ok=True)
            self.folder.rmdir()
            self.folder = None
        except OSError:
            pass


def main(args=None):
    import tkinter as tk
    from tkinter import ttk
    folder = Path((args or sys.argv[1:])[0])
    window = tk.Tk()
    window.geometry('520x180')
    window.resizable(False, False)
    window.protocol('WM_DELETE_WINDOW', window.iconify)
    frame = ttk.Frame(window,padding=24)
    frame.pack(fill='both',expand=True)
    text = tk.StringVar(value='正在启动工作台…')
    ttk.Label(frame,textvariable=text,wraplength=470).pack(anchor='w',pady=(0,20))
    bar = ttk.Progressbar(frame,mode='indeterminate')
    bar.pack(fill='x'); bar.start(20)
    deadline = time.monotonic()+300
    def poll():
        if (folder/'closed').exists() or time.monotonic()>deadline:
            window.destroy(); return
        try:
            state=json.loads((folder/'state.json').read_text(encoding='utf-8'))
            window.title(state['title']); text.set(state['message'])
        except (OSError,ValueError,KeyError):
            pass
        window.after(100,poll)
    window.after(0,poll)
    window.mainloop()


if __name__ == '__main__':
    main()
