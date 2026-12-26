"""Manual optional provider assistant. Not invoked by the ordinary launcher."""
from __future__ import annotations

import argparse
from contextlib import closing,contextmanager
from getpass import GetPassWarning,getpass
import json
import msvcrt
from pathlib import Path
import socket
import sqlite3
import sys
import time
import warnings

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))

from desktop_entry import config,control_home,owner_record,process_matches
from local_manual import create_only,fixed_windows_path
from local_port_settings import owned_ready_binding
from preview_probe import listener_rows
from qa_daily_bridge import DailyAnswerBridge,RegisteredOperator
from qa_provider import HOST,MODEL,DeepSeekTransport,valid_operator_secret
from shelf_answers import AnswerRejected
from shelf_store import CATALOG

def require(ok):
    if not ok:
        raise AnswerRejected("operator_not_the_current_local_workbench")

def owned_context():
    work,_=config()
    work=fixed_windows_path(work)
    record=owner_record(work)
    require(record is not None and process_matches(record))
    control=control_home(work,record["token"])
    f=fixed_windows_path(control/"ready.json")
    require(f.is_file() and f.stat().st_size<2048)
    ready=json.loads(f.read_bytes())
    require(owned_ready_binding(record,ready,listener_rows) and not (control/"stop").exists())
    catalog=fixed_windows_path(work/"profile"/CATALOG)
    require(catalog.is_file())
    def active():
        try:
            return not (control/"stop").exists() and owner_record(work)==record and process_matches(record)
        except (OSError,ValueError,RuntimeError):
            return False
    def same(ticket):
        with closing(sqlite3.connect(fixed_windows_path(catalog).as_uri()+"?mode=ro",uri=True,timeout=3)) as con:
            con.execute("PRAGMA query_only=ON")
            row=con.execute("""SELECT s.identity,s.revision
                             FROM shelf_state s JOIN shelf_items d ON d.id=?
                             WHERE s.singleton=1 AND d.state='active'""",(ticket.scope,)).fetchone()
            return row==(ticket.identity,ticket.revision)
    return control,active,same

@contextmanager
def one_manual_operator(area):
    p=fixed_windows_path(area/"manual-worker.lock",last_may_be_missing=True)
    try:
        create_only(p,b"W")
    except FileExistsError:
        pass
    require(p.is_file() and p.stat().st_size==1)
    with fixed_windows_path(p).open("r+b") as h:
        try:
            msvcrt.locking(h.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise AnswerRejected("existing_operator_in_this_workbench") from None
        try:
            yield
        finally:
            h.seek(0)
            msvcrt.locking(h.fileno(),msvcrt.LK_UNLCK,1)

class SingleProviderOnly:
    """Keep all actual socket operations inside one explicitly dispatched POST."""
    def __init__(self):
        self.armed=False
        self.connected_ports=set()
        self.real_dns=socket.getaddrinfo
        self.transport=DeepSeekTransport()
        sys.addaudithook(self.check)
        socket.getaddrinfo=self.only_dns

    def check(self,event,args):
        if event=="socket.__new__" and not self.armed:
            raise PermissionError("no_socket_without_confirmed_attempt")
        if event=="socket.getaddrinfo" and (not self.armed or args[:2]!=(HOST,443)):
            raise PermissionError("no_dns_for_another_destination")
        if event=="socket.connect" and (not self.armed or not isinstance(args[1],tuple) or
                                        len(args[1])<2 or args[1][:2] not in self.connected_ports):
            raise PermissionError("no_other_transport_destination")
        if event in {"socket.bind","socket.sendto","socket.sendmsg","socket.gethostbyaddr","socket.gethostbyname",
                     "socket.gethostbyname_ex","socket.getnameinfo","subprocess.Popen","os.system","os.startfile"}:
            raise PermissionError("ordinary_operator_has_no_other_network_or_process")

    def only_dns(self,host,port,*a,**kw):
        if not self.armed or (host,port)!=(HOST,443):
            raise PermissionError("no_dns_for_another_destination")
        resolved=self.real_dns(host,port,*a,**kw)
        self.connected_ports.update(x[4][:2] for x in resolved if isinstance(x[4],tuple) and x[4][1]==443)
        return resolved

    def send_once(self,wire,key):
        self.connected_ports.clear()
        self.armed=True
        try:
            return self.transport.send_once(wire,key)
        finally:
            self.armed=False
            self.connected_ports.clear()

def main(argv=None):
    p=argparse.ArgumentParser(description="手动启用文据的可选问答助手；普通启动不运行它。")
    p.add_argument("--manual-enable",action="store_true",help="交互式选择是否允许本轮逐次确认的联网问答")
    p.add_argument("--max-attempts",type=int,default=1,choices=range(1,6),help="这一轮的最多发送次数（失败计入）")
    p.add_argument("--minutes",type=int,default=12,choices=range(1,21),help="这一轮的本机助手有效期")
    arg=p.parse_args(argv)
    if not arg.manual_enable or not sys.stdin.isatty() or not sys.stdout.isatty():
        print("没有交互式人工启用。文据仍然可以在本机查原文。")
        return 2
    try:
        control,active,same=owned_context()
        bridge=DailyAnswerBridge(control)
        # Keep the short lease marker outside the app's transient control tree.
        # Windows should be able to clear that tree while the helper winds down.
        with one_manual_operator(control.parent.parent):
            print(f"可选服务：官方 {MODEL}。这轮至多 {arg.max_attempts} 次、至多 {arg.minutes} 分钟。"
                  "每次仍需在文据页面单独预览并确认；失败也计一次，不重试。供应商可按用量扣费。")
            if input("确认开启本次助手，请输入“启用”（其他输入退出）：").strip()!="启用":
                print("未开启；没有发送。")
                return 0
            with warnings.catch_warnings():
                # If hidden console input is unavailable, refuse rather than
                # accidentally echoing a credential in a redirected terminal.
                warnings.simplefilter("error",GetPassWarning)
                key=getpass("只为本次助手输入 API 密钥（不显示、不写入文件）：")
            if not valid_operator_secret(key) or not active():
                print("没有可用配置或工作台已关闭；没有发送。可继续找原文。")
                return 2
            op=RegisteredOperator(bridge,max_attempts=arg.max_attempts,minutes=arg.minutes,
                                  mode="official_deepseek",active_session=active,
                                  same_revision=same,transport=SingleProviderOnly())
            try:
                op.announce()
                print("问答助手已准备。回到文据选择资料、开启问答并在预览后确认；关闭本窗口可结束本次助手。")
                while op.live():
                    op.announce()
                    for ticket in bridge.iter_released():
                        if not op.live():
                            break
                        try:
                            op.visit(ticket,key)
                        except (AnswerRejected,ValueError,RuntimeError,sqlite3.Error,OSError):
                            print("本次请求未能完成核对。可继续查原文；不会自动重试。")
                    if op.live():
                        time.sleep(0.7)
            finally:
                op.gone()
                key=None
            print("问答助手已结束。未确认或已过期的内容不会发送；查原文仍可用。")
            return 0
    except (AnswerRejected,OSError,ValueError,RuntimeError,EOFError,KeyboardInterrupt,GetPassWarning):
        print("问答助手未能启动或已退出。没有开放额外端口；仍可查本机原文。")
        return 2

if __name__=="__main__":
    raise SystemExit(main())
