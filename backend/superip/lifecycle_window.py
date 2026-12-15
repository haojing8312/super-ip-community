"""Native recovery is available before the WebView, service or Store starts."""
from __future__ import annotations

import os
from pathlib import Path

from . import installation_lifecycle as lifecycle


def recovery_window(default):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from .oem import app_name
    window = tk.Tk()
    window.title(app_name())
    window.geometry('680x400')
    window.minsize(620, 360)
    frame = ttk.Frame(window, padding=24)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='恢复工作目录', font=('Microsoft YaHei UI', 16)).pack(anchor='w', pady=(0, 14))
    summary = tk.StringVar()
    ttk.Label(frame, textvariable=summary, wraplength=610).pack(anchor='w', pady=(0, 12))
    detail = tk.StringVar()
    ttk.Label(frame, textvariable=detail, wraplength=610).pack(anchor='w', pady=(0, 16))
    state, accepted = {}, False

    def refresh():
        nonlocal state
        state = lifecycle.inspect_installation(default)
        summary.set(state['message'])
        detail.set('原资料目录：' + state['active'])
        resume_button['state'] = 'normal' if state['status'] == 'cleanup_pending' else 'disabled'
        for button in (existing_button, new_button):
            button['state'] = 'disabled' if state['status'] == 'cleanup_pending' else 'normal'

    def run(action):
        nonlocal accepted
        try:
            if action == 'retry':
                refresh()
                if state['status'] in ('ready', 'clean'):
                    accepted = True
                    window.destroy()
                return
            if action == 'resume':
                if messagebox.askyesno(app_name(), '继续上次已经选择的资料清理？清理范围沿用原卸载选择。', parent=window):
                    lifecycle.resume_cleanup(default)
                    refresh()
                return
            selected = filedialog.askdirectory(title='选择已有资料目录' if action == 'existing' else '选择新的资料保存位置', parent=window)
            if not selected:
                return
            if action == 'new':
                from .workdir import NEW_DATA_DIR_NAME
                selected = str(Path(selected) / NEW_DATA_DIR_NAME)
                if not messagebox.askyesno(app_name(), '在下面位置新建资料库？原目录的资料将保留。\n\n' + selected, parent=window):
                    return
            lifecycle.recover_location(default, action=action, selected=selected, fingerprint=state['fingerprint'])
            accepted = True
            window.destroy()
        except Exception as exc:
            messagebox.showerror(app_name(), getattr(exc, 'message', '处理未完成，原资料已保留。请检查目录权限后重试。'), parent=window)
            refresh()

    actions = ttk.Frame(frame)
    actions.pack(fill='x', pady=8)
    existing_button = ttk.Button(actions, text='选择已有资料', command=lambda: run('existing'))
    existing_button.pack(side='left', padx=(0, 8))
    new_button = ttk.Button(actions, text='新建工作目录', command=lambda: run('new'))
    new_button.pack(side='left', padx=(0, 8))
    ttk.Button(actions, text='重新检查', command=lambda: run('retry')).pack(side='left')
    resume_button = ttk.Button(frame, text='继续上次资料清理', command=lambda: run('resume'))
    resume_button.pack(anchor='w', pady=8)

    def open_diagnostics():
        folder = lifecycle.state_root(default)
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == 'nt':
            os.startfile(str(folder))

    ttk.Button(frame, text='打开诊断记录', command=open_diagnostics).pack(anchor='w', pady=8)
    refresh()
    window.mainloop()
    return accepted


def ensure_startup_location():
    from .config import load_configuration_environment
    from .workdir import isolated_data_dir_override
    load_configuration_environment()
    if isolated_data_dir_override() is not None:
        return True
    default = lifecycle.default_root()
    state = lifecycle.inspect_installation(default)
    if state['status'] in ('ready', 'clean'):
        return True
    lifecycle.diagnostic(default, 'startup', {key: state[key] for key in ('status', 'message', 'active')})
    return recovery_window(default)


def uninstall_choice(plan):
    import tkinter as tk
    from tkinter import messagebox, ttk
    from .oem import app_name
    window = tk.Tk()
    window.title(app_name())
    window.geometry('720x510')
    window.minsize(620, 420)
    frame = ttk.Frame(window, padding=24)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='卸载工作台', font=('Microsoft YaHei UI', 16)).pack(anchor='w', pady=(0, 12))
    ttk.Label(frame, text='默认保留项目、素材和历史记录，重新安装后可继续使用。', wraplength=650).pack(anchor='w', pady=8)
    clear = tk.BooleanVar(value=False)
    ttk.Checkbutton(frame, text='同时清除本机资料（无法撤销）', variable=clear).pack(anchor='w', pady=8)
    listing = tk.Text(frame, height=11, wrap='word')
    listing.pack(fill='both', expand=True, pady=8)
    listing.insert('1.0', '选择清除时处理以下资料目录：\n' + '\n'.join(plan['roots'] + plan.get('backups', [])) +
                   ('\n\n以下目录无法确认归属或无法访问，将保留：\n' + '\n'.join(plan['retained']) if plan['retained'] else '') +
                   '\n\n工作目录设置与本工作台的恢复备份也会清除。外部原始素材和其他软件资料会保留。')
    listing.configure(state='disabled')
    result = None

    def accept():
        nonlocal result
        if clear.get() and not messagebox.askyesno(app_name(), '确定永久清除上面列出的本机资料？请先保存需要的项目和素材。', parent=window, default='no'):
            return
        try:
            result = lifecycle.approve_uninstall(plan, clear.get())
        except Exception as exc:
            messagebox.showerror(app_name(), getattr(exc, 'message', '卸载准备未完成。请关闭工作台并重新运行卸载。'), parent=window)
        window.destroy()

    actions = ttk.Frame(frame)
    actions.pack(fill='x', pady=12)
    ttk.Button(actions, text='取消', command=window.destroy).pack(side='right')
    ttk.Button(actions, text='继续卸载', command=accept).pack(side='right', padx=8)
    window.mainloop()
    return result


def command(argv):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['lifecycle-uninstall-plan', 'lifecycle-uninstall-apply'])
    parser.add_argument('--result', required=True)
    parser.add_argument('--plan')
    parser.add_argument('--interactive', action='store_true')
    args = parser.parse_args(argv)
    default = None
    try:
        from .config import load_configuration_environment
        load_configuration_environment()
        default = lifecycle.default_root()
        if args.command == 'lifecycle-uninstall-plan':
            plan = lifecycle.uninstall_plan(default)
            path = uninstall_choice(plan) if args.interactive else lifecycle.approve_uninstall(plan)
            result = {'status': 'ready', 'plan': str(path)} if path else {'status': 'cancelled'}
        else:
            result = lifecycle.apply_uninstall(args.plan, default)
        code = 0 if result['status'] != 'cancelled' else 1
    except Exception as exc:
        code = 70
        result = {'status': 'failed', 'code': getattr(exc, 'code', 'lifecycle_failed'),
                  'message': getattr(exc, 'message', '卸载准备未完成，程序和未清理的资料已保留。请检查目录权限后重试。')}
    try:
        if default is not None:
            result['diagnostic'] = lifecycle.diagnostic(default, args.command, result)
        lifecycle.atomic_json(args.result, result)
        if result.get('plan') and code == 0:
            Path(args.result).with_suffix('.plan').write_text(result['plan'], encoding='utf-8')
    except OSError:
        return 70
    return code
