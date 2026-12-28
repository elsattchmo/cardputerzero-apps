import argparse
import getpass
import os
import sys

from . import __version__
from .config import PORT, SHORT_PORT, TLS_PORT, Config, hash_password, write_password, MAX_PASSWORD


def main(argv=None):
    p = argparse.ArgumentParser(prog="jbweb")
    p.add_argument("--version", action="version", version="jbweb " + __version__)
    p.add_argument("--state", default="/var/lib/jbweb")
    p.add_argument("--etc", default="/etc/jbweb")
    p.add_argument("--run", default="/run/jbweb")
    p.add_argument("--jumpbox-ctl", default="/run/jumpbox/ctl")
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--tls-port", type=int, default=TLS_PORT)
    p.add_argument("--short-port", type=int, default=SHORT_PORT)
    p.add_argument("command", choices=["serve", "passwd"])
    a = p.parse_args(argv)
    cfg = Config(a.state, a.etc, a.run, a.jumpbox_ctl, a.port, a.tls_port, a.short_port)
    if a.command == "passwd":
        pw = getpass.getpass("New web password: ")
        if not 8 <= len(pw) <= MAX_PASSWORD or pw != getpass.getpass("Again: "):
            sys.exit("passwords differ, or length is not 8-%d characters" % MAX_PASSWORD)
        write_password(cfg.password_path, hash_password(pw))
        if os.path.exists(cfg.db_path):  # the running daemon's memory is not touched; its stale pending is caught by show-once
            import sqlite3
            db = sqlite3.connect(cfg.db_path, timeout=5, isolation_level=None)
            db.execute("DELETE FROM sessions")
            db.execute("INSERT OR REPLACE INTO settings VALUES('pw_shown','true')")
            db.close()
            if os.geteuid() == 0:  # root must not leave db files the service user cannot open
                import pwd
                try:
                    u = pwd.getpwnam("jbweb")
                except KeyError:
                    u = None
                for f in (cfg.db_path, cfg.db_path + "-wal", cfg.db_path + "-shm"):
                    if u and os.path.exists(f):
                        os.chown(f, u.pw_uid, u.pw_gid)
        return 0
    import asyncio
    import logging
    from .ctl import Ctl
    from .server import App
    from .store import Store
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    here = os.path.dirname(os.path.abspath(__file__))
    app = App(Store(cfg.db_path), Ctl(cfg.jumpbox_ctl), os.path.join(here, "modules"),
              os.path.join(os.path.dirname(here), "static"), cfg)
    from .auth import Auth
    auth = Auth(app, app.store, cfg)
    from .modules import Modules, add_private
    if add_private():
        logging.info("jbweb-private add-on loaded")
    mods = Modules(app)
    app.mods = mods   # the links module's alignment beep reaches the intercom's audio helper through it
    from .power import Power
    power = Power(app, mods)
    from .alerts import Alerts
    from .joblog import JobLog
    from .sched import Sched
    alerts = Alerts(app, mods)
    sched = Sched(app, mods, JobLog(app).export)
    from .system import System
    System(app, mods)
    from .bluetooth import Bluetooth
    bt = Bluetooth(app)
    from .ioports import IO
    io = IO(app)
    from .firewall import Firewall
    fw = Firewall(app, mods)
    from .devctl import DevCtl
    dev = DevCtl(app, mods, power)

    async def run():
        from concurrent.futures import ThreadPoolExecutor
        # each thread costs RSS; not fewer: pwsock's 1 s deadline must not queue behind systemctl/ntfy/backup jobs
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(4, thread_name_prefix="jbw"))
        srv = await auth.start_pwsock()
        app.loop = asyncio.get_running_loop()  # module jobs are scheduled on it
        mods.load()
        power.start()
        alerts.start()
        fw.start()
        bt.start()
        dev.start()
        io.cap.start()
        sched.plan()
        try:
            await app.serve()
        finally:
            sched.close()
            mods.close()
            srv.close()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
