"""Start the authenticated Agent against the matching microservice gateway."""
import argparse
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="Use the isolated test services")
    parser.add_argument("--with-frontend", action="store_true")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--restart", action="store_true")
    actions.add_argument("--stop", action="store_true")
    actions.add_argument("--status", action="store_true")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    deployment = here.parent / "enjoy-rent" / "infra" / "micro"
    if not (deployment / "runner.py").is_file():
        raise SystemExit("Expected the matching enjoy-rent/infra/micro deployment next to rent-agent.")
    sys.path.insert(0, str(deployment))
    import protected_state
    import runner

    from deploy import operation_lock

    env = "test" if args.test else "dev"
    action = "stop" if args.stop else "restart" if args.restart else "status" if args.status else "start"
    names = ["agent"] + (["web"] if args.with_frontend else [])
    try:
        with operation_lock():
            if action in {"start", "restart"}:
                runner.check()
                protected_state.verify(env)
                if not runner.owned(runner.path(env, "gateway")) or not runner.ready(env, "gateway"):
                    raise SystemExit("Start the matching local microservice gateway first.")
            runner.main([action, env, *names])
        if action in {"start", "restart"}:
            print(runner.url(env, "gateway") + "/api/agent/v1/health")
            if args.with_frontend:
                print(runner.url(env, "web") + "/agent")
    except runner.budget.BudgetExceeded as exc:
        raise SystemExit(runner.emergency(exc.notice)) from None


if __name__ == "__main__":
    main()
