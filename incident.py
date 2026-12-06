import argparse
import json
import sys
import traceback

from service import PeerUnavailable
from tests.support import SESSION, Weekend, redemption


class Scene:
    def __init__(self, weekend, label, failures):
        self.weekend = weekend
        self.label = label
        self.failures = failures

    def call(self, side, path, body=None):
        return self.weekend.call(side, path, body)

    def setup(self, side, path, body=None):
        code, result = self.call(side, path, body)
        if code != 200:
            raise RuntimeError((self.label, path, code, result))
        return result

    def check(self, event, actual, expected):
        if actual == expected:
            return True
        self.failures.append({"case": self.label, "event": event,
                              "expected": expected, "actual": actual})
        return False

    def deposit(self, fund):
        self.setup("allocation", "/deposits", {"session": SESSION, "fund": fund,
                   "batch_id": "top-" + fund, "amount": 3})

    def assess(self, application, project, amount):
        self.setup("allocation", "/assessments", {"application_id": application,
                   "project_id": project, "donation": amount})

    def promise(self, application, amount, funds):
        return self.call("allocation", "/promises", {"session": SESSION,
                         "application_id": application, "amount": amount, "funds": funds})

    def issue(self):
        self.setup("allocation", "/vouchers", {"session": SESSION, "voucher_id": "v-2",
                   "amount": 2, "funds": ["A", "B"]})
        self.setup("cashier", "/voucher-pickups", {"voucher_id": "v-2"})

    def lost_reply(self, payload):
        relay = self.weekend.to_cashier.server
        relay.drop_after = ("POST", "/redemptions")
        try:
            self.call("to_cashier", "/redemptions", payload)
        except PeerUnavailable:
            if relay.drop_after is not None:
                raise
        else:
            raise RuntimeError("relay did not withhold the redemption response")
        return self.call("cashier", "/receipts/" + payload["request_id"])


def verdict(response):
    code, body = response
    return code, body.get("status")


def complete_payments(scene, voucher, dedicated):
    shared_request = redemption("class-pay", "class")
    shared = scene.lost_reply(shared_request)
    if not scene.check("ordinary receipt", verdict(shared), (200, "paid")):
        return
    split = shared[1].get("allocations", {})
    first_fund = next(iter(voucher["allocations"]))
    limits = {"A": 4 - dedicated, "B": 4}
    limits[first_fund] -= 2
    fits = (set(split) <= set(limits) and sum(split.values()) == 3
            and all(0 < value <= limits[fund] for fund, value in split.items()))
    scene.check("ordinary split protects the other promise",
                True if fits else {"actual_split": split, "limits": limits}, True)
    scene.weekend.restart()
    scene.check("same ordinary request replays actual receipt",
                scene.call("cashier", "/redemptions", shared_request), shared)
    changed = redemption("class-pay", "dedicated")
    scene.check("changed source for same request", scene.call("cashier", "/redemptions", changed)[0], 409)
    if not scene.check("ordinary confirmation", scene.call("allocation", "/receipts/class-pay"), shared):
        return
    second = scene.call("cashier", "/redemptions", redemption("dedicated-pay", "dedicated"))
    if not scene.check("dedicated receipt", verdict(second), (200, "paid")):
        return
    scene.check("dedicated actual split", second[1].get("allocations"), {"A": dedicated})
    scene.check("dedicated confirmation", scene.call("allocation", "/receipts/dedicated-pay"), second)
    closing = scene.call("allocation", "/closings", {"session": SESSION, "statement_id": "book"})
    if not scene.check("closing status", verdict(closing), (200, "signed")):
        return
    receipts = [voucher, shared[1], second[1]]
    totals = {fund: sum(receipt["allocations"].get(fund, 0) for receipt in receipts) for fund in ("A", "B")}
    scene.check("closing actual postings", closing[1].get("postings"), receipts)
    scene.check("closing totals", closing[1].get("totals"), totals)
    scene.weekend.restart()
    scene.check("historical statement", scene.call("allocation", "/closings/book"), closing)


def run_case(fund, expanded, failures):
    label = ("joint-capacity-" if expanded else "lost-voucher-ack-") + fund
    with Weekend() as weekend:
        scene = Scene(weekend, label, failures)
        scene.deposit("B")
        if expanded:
            scene.deposit("A")
            scene.issue()
        scene.assess("class", "shared", 3)
        shared = scene.promise("class", 3, ["A", "B"])
        if not scene.check("initial ordinary commitment", verdict(shared), (200, "committed")):
            return
        if not expanded:
            scene.deposit("A")
            scene.issue()
        voucher = scene.lost_reply(redemption("voucher-paid", "v-2", fund))
        if not scene.check("offline receipt", verdict(voucher), (200, "paid")):
            return
        scene.check("offline actually selected fund", voucher[1].get("allocations"), {fund: 2})
        dedicated = 2 if expanded else 3
        scene.assess("dedicated", "dedicated", dedicated)
        peer = weekend.to_cashier.server
        peer.withheld.add("/receipts/voucher-paid")
        peer.withheld.add("/ledger/" + SESSION)
        try:
            before = scene.promise("dedicated", dedicated, ["A"])
            scene.check("application while voucher outcome unknown", verdict(before),
                        (200, "committed") if expanded else (202, "pending"))
            if expanded:
                payment = scene.call("cashier", "/redemptions", redemption("class-pay", "class"))
                ledger = scene.setup("cashier", "/ledger/" + SESSION)
                if verdict(payment) == (200, "paid"):
                    learned = scene.call("allocation", "/receipts/voucher-paid")
                    if learned != voucher:
                        scene.check("ordinary payment before voucher is verifiable", verdict(payment),
                                    (202, "pending"))
                        return
                    scene.check("first payment is in the ledger", ledger.get("postings"), [voucher[1], payment[1]])
                else:
                    scene.check("ordinary payment when no common split exists", verdict(payment), (202, "pending"))
                    scene.check("only the voucher has been debited", ledger.get("postings"), [voucher[1]])
        finally:
            peer.withheld.remove("/receipts/voucher-paid")
            peer.withheld.remove("/ledger/" + SESSION)
        if not scene.check("voucher confirmation", scene.call("allocation", "/receipts/voucher-paid"), voucher):
            return
        after = scene.promise("dedicated", dedicated, ["A"])
        if not expanded and fund == "A":
            scene.check("application after voucher debited A", verdict(after), (409, "insufficient"))
        elif scene.check("protected dedicated commitment", verdict(after), (200, "committed")):
            complete_payments(scene, voucher[1], dedicated)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the matching-fund incident against both local services")
    parser.add_argument("--contract", action="store_true", help="also check jointly fundable commitments")
    arguments = parser.parse_args(argv)
    failures = []
    try:
        for fund in ("A", "B"):
            run_case(fund, False, failures)
            if arguments.contract:
                run_case(fund, True, failures)
    except Exception:
        print("EXERCISE_ENV_OR_INVOCATION_ERROR", file=sys.stderr)
        traceback.print_exc()
        return 2
    if failures:
        for item in failures:
            print(json.dumps(item, ensure_ascii=False, sort_keys=True))
        print("QINGHE_VOUCHER_COMMITMENT_MISMATCH")
        return 1
    print("Confirmed application verdicts, actual debits and historical receipts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
