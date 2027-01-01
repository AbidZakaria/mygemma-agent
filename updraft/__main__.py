"""Start Updraft.

    py -3.12 -m updraft                      floating bar (Ctrl+Alt+Space, hold F8 to talk)
    py -3.12 -m updraft --task "open notepad and type hi"   one task, no bar
    py -3.12 -m updraft --screen             print what the agent sees in the front window
"""
import argparse
import sys
import time

from . import config


def main():
    ap = argparse.ArgumentParser(prog="updraft")
    ap.add_argument("--task", action="append", help="run a task from the command line (repeat for several, same session)")
    ap.add_argument("--screen", action="store_true", help="print the numbered screen of the front window")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds to wait before --task or --screen")
    ap.add_argument("--no-confirm", action="store_true", help="refuse risky actions instead of auto-approving (CLI)")
    ap.add_argument("--no-voice", action="store_true")
    args = ap.parse_args()
    cfg = config.load()
    if args.no_voice:
        cfg["voice"] = False

    if args.screen or args.task:
        import uiautomation as auto
        from . import eyes
        from .session import ConsoleUI, Session
        with auto.UIAutomationInitializerInThread():
            if args.delay:
                time.sleep(args.delay)
            if args.screen:
                s = eyes.observe("", max_elements=cfg["max_elements"])
                print(s.text())
                print("\n(%d elements via %s in %.0f ms, ~%d tokens)" % (len(s.elements), s.source, s.ms, len(s.text()) / 3.2))
                return 0
            sess = Session(cfg, ConsoleUI(auto_confirm=not args.no_confirm))
            print("warming up %s..." % cfg["model"], flush=True)
            print("ready in %.1f s" % sess.brain.warmup(), flush=True)
            ok = True
            for task in args.task:
                print("\n>>> %s" % task, flush=True)
                out = sess.run(task)
                ok = ok and out["ok"]
                for st in out["steps"]:
                    print("  step %d: see %d el via %s %dms | prompt %s tok, read %.1fs | first cmd %ss | model %.1fs | ctx %s" % (
                        st["step"], st["elements"], st["source"], st["observe_ms"], st["prompt_tokens"],
                        st["prompt_s"], st["first_token_s"], st["model_s"], st.get("context")))
                    print("         reply: %s" % st["reply"].strip().replace("\n", " | "))
            return 0 if ok else 1

    from .app import App
    App(cfg).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
