"""Foreground local workbench lifecycle. The two shipped CMD files call this entry."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as wt
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import sys
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))

from local_manual import canonical, create_only, fixed_windows_path
from local_port_settings import first_check, owned_ready_binding, valid_port
from preview_probe import listener_rows
from preview_support import HOST, ORIGIN, PORT, PORT_CHOICE, ROOT, RUNS, PreviewError, child, runtime_home, runtime_root
from run_local_preview import main as preview
from thin_reader import ERRORS

ACTIVE="active-workbench.json"
LEASE="workbench.lock"
TOKEN=re.compile(r"[0-9a-f]{32}\Z")
WINDOWS_WAIT_OBJECT_0=0
WINDOWS_WAIT_TIMEOUT=258
GRADIO_SITE=ROOT/".venv"/"Lib"/"site-packages"
PDF_SITE=ROOT/"_deps"/"pdf"
DEFAULT_WORK=RUNS/"my-workbench"


class WorkbenchError(RuntimeError):
    pass


class LeaseBusy(WorkbenchError):
    pass


K=ctypes.WinDLL("kernel32",use_last_error=True)
K.OpenProcess.argtypes=(wt.DWORD,wt.BOOL,wt.DWORD)
K.OpenProcess.restype=wt.HANDLE
K.GetCurrentProcess.argtypes=()
K.GetCurrentProcess.restype=wt.HANDLE
K.GetProcessTimes.argtypes=(wt.HANDLE,ctypes.POINTER(wt.FILETIME),ctypes.POINTER(wt.FILETIME),
                           ctypes.POINTER(wt.FILETIME),ctypes.POINTER(wt.FILETIME))
K.GetProcessTimes.restype=wt.BOOL
K.WaitForSingleObject.argtypes=(wt.HANDLE,wt.DWORD)
K.WaitForSingleObject.restype=wt.DWORD
K.CloseHandle.argtypes=(wt.HANDLE,)
K.CloseHandle.restype=wt.BOOL


def creation_time(handle):
    times=[wt.FILETIME() for _ in range(4)]
    if not K.GetProcessTimes(handle,*map(ctypes.byref,times)):
        raise WorkbenchError("无法核对进程创建时间。")
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


@contextmanager
def lookup_process(pid):
    # Query and wait only. No PROCESS_TERMINATE or process-name matching.
    handle=K.OpenProcess(0x00100000 | 0x1000,False,pid)
    if not handle:
        # 87: no such process. Do not interpret permission failures as gone.
        if ctypes.get_last_error()!=87:
            raise WorkbenchError("没有权限或无法核对记录中的进程；不会停止其他进程。")
        yield None
        return
    try:
        yield handle
    finally:
        K.CloseHandle(handle)


def process_matches(record):
    with lookup_process(record["pid"]) as handle:
        if handle is None or creation_time(handle)!=record["created"]:
            return False
        result=K.WaitForSingleObject(handle,0)
        if result not in (WINDOWS_WAIT_OBJECT_0,WINDOWS_WAIT_TIMEOUT):
            raise WorkbenchError("无法核对该进程是否已经退出。")
        return result==WINDOWS_WAIT_TIMEOUT


def dependency_sites():
    """Use the candidate's own environment or a deliberately selected existing one."""
    hinted = os.environ.get("WENJU_GRADIO_SITE")
    chosen = Path(hinted) if hinted else GRADIO_SITE
    executable = Path(sys.executable)
    if not hinted and not chosen.is_dir() and executable.parent.name.casefold() == "scripts":
        env = executable.parent.parent
        if (env/"pyvenv.cfg").is_file():
            chosen = env/"Lib"/"site-packages"
    pdf_hint = os.environ.get("WENJU_PDF_SITE")
    pdf = Path(pdf_hint) if pdf_hint else PDF_SITE
    if not chosen.is_absolute() or not pdf.is_absolute():
        raise WorkbenchError("依赖位置须是明确的本机目录。")
    return chosen, pdf


def config():
    value=os.environ.get("WENJU_WORKBENCH_RUN_DIR")
    folder=Path(value).absolute() if value else DEFAULT_WORK
    # Only a direct child of this candidate's runs can become workbench state.
    if folder.parent!=RUNS or ".." in folder.parts:
        raise WorkbenchError("运行数据必须放在此候选 runs 下的直接子目录。")
    requested=os.environ.get("WENJU_WORKBENCH_LIMIT_SECONDS","3600")
    if not requested.isascii() or not requested.isdecimal() or not 30 <= int(requested) <= 3600:
        raise WorkbenchError("本机运行时限须为 30 至 3600 秒。")
    return folder,int(requested)


@contextmanager
def lease(work,fresh=False):
    lock=fixed_windows_path(work/LEASE,last_may_be_missing=fresh)
    if fresh and not lock.exists():
        try:
            create_only(lock,b"W")
        except FileExistsError:
            pass
    lock=fixed_windows_path(lock)
    if not lock.is_file() or lock.stat().st_size!=1:
        raise WorkbenchError("文据运行锁异常，不会使用不认识的文件。")
    with lock.open("r+b") as file:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            raise LeaseBusy("这个资料夹已有运行中的文据入口。") from exc
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(),msvcrt.LK_UNLCK,1)


def active_path(work):
    return fixed_windows_path(work/ACTIVE,last_may_be_missing=True)


def owner_record(work):
    target=active_path(work)
    if not target.exists():
        return None
    if not target.is_file() or target.stat().st_size>2048:
        raise WorkbenchError("本机运行记录无效，未执行停止或清理。")
    record=json.loads(target.read_text(encoding="utf-8"))
    if (not isinstance(record,dict) or set(record)!={"version","pid","created","token","port"}
            or record["version"]!=2 or not valid_port(record["port"]) or not isinstance(record["token"],str) or not TOKEN.fullmatch(record["token"])
            or type(record["pid"]) is not int or not 0 < record["pid"] <= 0xffffffff
            or type(record["created"]) is not int or not 0 < record["created"] <= 0xffffffffffffffff):
        raise WorkbenchError("本机运行记录无效，未执行停止或清理。")
    return record


def control_home(work,token, *, may_be_missing=False):
    if not isinstance(token,str) or not TOKEN.fullmatch(token):
        raise WorkbenchError("无法核对启动实例。")
    parent=fixed_windows_path(work/"control")
    if parent.parent!=work or not parent.is_dir():
        raise WorkbenchError("控制目录不是这个候选的本机目录。")
    target=fixed_windows_path(parent/token,last_may_be_missing=may_be_missing)
    if target.parent!=parent or target.resolve()!=target:
        raise WorkbenchError("不是该启动实例的控制目录。")
    return target


def clean_control(work,token):
    """Delete only an exact owned run-control directory after checking every node."""
    control=control_home(work,token,may_be_missing=True)
    if not control.exists():
        return
    if not control.is_dir():
        raise WorkbenchError("运行控制目录形态异常，保留它，不触碰资料夹。")
    stack=[control]
    while stack:
        for inner in stack.pop().iterdir():
            safe=fixed_windows_path(inner)
            if not safe.resolve().is_relative_to(control):
                raise WorkbenchError("发现非本轮控制目录内容，未清理。")
            if safe.is_dir():
                stack.append(safe)
            elif not safe.is_file():
                raise WorkbenchError("发现非普通控制文件，未清理。")
    shutil.rmtree(control)


def forget(work, record):
    if owner_record(work)!=record:
        raise WorkbenchError("运行所有者状态已改变，保留现有记录。")
    clean_control(work,record["token"])
    active_path(work).unlink()


def emit(state, message, **values):
    print(message,flush=True)
    print("WENJU_STATUS "+json.dumps({"state":state,**values},ensure_ascii=False),flush=True)


def launch(*, dry=False):
    if PORT_CHOICE.port is None:
        emit("port_config_invalid", PORT_CHOICE.message)
        return 2
    where,limit=config()
    gradio_site,pdf_site=dependency_sites()
    recovered=os.environ.get("WENJU_WORKBENCH_RESTORED")
    if dry and where==DEFAULT_WORK:
        raise WorkbenchError("干跑必须用单独的测试运行目录，不能碰日用资料夹。")
    if not dry:
        verdict=first_check(PORT, listener_rows)
        if verdict.blocks_start:
            emit(verdict.state,verdict.message,host=HOST,port=PORT,own_start_attempted=False)
            return 3
        if verdict.state=="reservations_uncertain":
            emit(verdict.state,verdict.message,host=HOST,port=PORT)
    work=runtime_home(where,create=True)
    with lease(work,fresh=True):
        child(work,"control")
        old=owner_record(work)
        if old is not None:
            if process_matches(old):
                raise WorkbenchError("上次启动进程还在，未做新启动或清理。")
            forget(work,old)
        owner={"version":2,"pid":os.getpid(),"created":creation_time(K.GetCurrentProcess()),"token":uuid4().hex,"port":PORT}
        if not dry:
            create_only(active_path(work),canonical(owner))
        # The same local profile is reused. Only control/cache is unique per use.
        params=["--dry-run" if dry else "--serve-local","--run-dir",str(work),
                "--control",owner["token"],"--gradio-site",str(gradio_site),
                "--pdf-site",str(pdf_site),"--limit-seconds",str(limit)]
        if recovered:
            params.extend(("--restored",recovered))
        try:
            if not dry:
                print(f"文据正在启动：{ORIGIN}。请自行打开该地址；退出请双击同目录的「退出文据.cmd」。",flush=True)
            status=preview(params,managed_workbench=True)
        finally:
            # The inner server has closed its approved bind before we delete
            # transient control data; the persistent profile is never included.
            own=[p for p in listener_rows(None) if p["pid"]==os.getpid()]
            if own:
                raise WorkbenchError("进程仍有监听，未清理控制目录。")
            if dry:
                clean_control(work,owner["token"])
            else:
                forget(work,owner)
        if status == 0:
            emit("dry_complete" if dry else "service_exited",
                 "干跑完成，未启动服务。" if dry else "文据的本机进程已结束，资料夹仍保留。",
                 code=status, own_listener_gone=True)
        else:
            emit("dry_failed" if dry else "service_unexpected_exit",
                 "干跑未通过，未启动服务。" if dry else "本机入口未能完成，本次进程已结束。",
                 code=status, own_listener_gone=True)
        return status


def stop():
    path,_=config()
    if not runtime_root().exists():
        emit("not_running","这个候选还没有启动过，无需退出。")
        return 0
    check=fixed_windows_path(path,last_may_be_missing=True)
    if not check.exists():
        emit("not_running","这个候选没有运行中的文据，无需退出。")
        return 0
    work=runtime_home(check)
    record=owner_record(work)
    if record is None or not process_matches(record):
        emit("not_running","没有核对到此候选正在运行的文据；没有停止其他程序。")
        return 0
    try:
        with lease(work):
            emit("not_owned","运行锁未被此启动占用，不会停止其他进程。")
            return 2
    except LeaseBusy:
        pass
    # A ready proof, creation stamp, TCP owner and matching lock must all
    # identify our session. Stop writes a file; it sends no process kill.
    target=control_home(work,record["token"],may_be_missing=True)
    if not target.exists():
        raise WorkbenchError("文据还在启动，没有写入停止请求。请稍后再试。")
    ready=fixed_windows_path(target/"ready.json",last_may_be_missing=True)
    if not ready.is_file():
        raise WorkbenchError("文据刚启动或还没就绪，请稍后再点退出。")
    evidence=json.loads(ready.read_text(encoding="utf-8"))
    if not owned_ready_binding(record,evidence,listener_rows):
        emit("not_owned","运行记录与回环监听不一致，未写入停止请求，也未停止其他进程。")
        return 2
    with lookup_process(record["pid"]) as handle:
        if (handle is None or creation_time(handle)!=record["created"]
                or Wait_state(handle)!=WINDOWS_WAIT_TIMEOUT or owner_record(work)!=record):
            emit("not_owned","运行实例已变化，未停止任何进程。")
            return 2
        token=fixed_windows_path(target/"stop",last_may_be_missing=True)
        if not token.exists():
            try:
                create_only(token,b"please stop this specific workbench\n")
            except FileExistsError:
                pass
        if K.WaitForSingleObject(handle,15000)!=WINDOWS_WAIT_OBJECT_0:
            raise WorkbenchError("已请求停止，但没确认正常退出；没有强制结束任何进程。")
    left=[row for row in listener_rows(None) if row["pid"]==record["pid"]]
    if left:
        raise WorkbenchError("未确认本轮监听消失，没有触碰其他程序。")
    emit("stopped","文据已正常退出。已保留资料夹，没修改原文件。",
         own_listener_gone=True, control_removed=not target.exists(), port_free=not listener_rows(record["port"]), port=record["port"])
    return 0


def Wait_state(handle):
    return K.WaitForSingleObject(handle,0)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=["start","stop"])
    args=parser.parse_args()
    try:
        if args.operation=="start":
            return launch(dry=os.environ.get("WENJU_WORKBENCH_DRY_RUN")=="1")
        return stop()
    except (LeaseBusy,WorkbenchError,PreviewError,*ERRORS) as exc:
        emit("not_verified",str(exc))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
