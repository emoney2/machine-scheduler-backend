from datetime import date

import sales_commission as sc


def test_rep_pay_due_is_end_of_following_month():
    assert sc.rep_pay_due_for(date(2026, 12, 10)) == date(2027, 1, 31)
    assert sc.rep_pay_due_for(date(2027, 1, 31)) == date(2027, 2, 28)
    assert sc.rep_pay_due_for(date(2026, 7, 1)) == date(2026, 8, 31)


def test_realign_rep_pay_due_only_touches_unpaid_reps():
    rows = [sc.LEDGER_HEADERS,
            ["111", "1001", "5", "Rep A", "100", "10%", "10", "Y", "12/10/2026", "12/31/2026", "", "", ""],
            ["222", "1002", "6", "Rep A", "100", "10%", "10", "Y", "11/5/2026", "11/30/2026", "Y", "12/1/2026", ""],
            ["333", "1003", "7", "Rep A", "100", "10%", "10", "N", "", "", "", "", ""],
            ["444", "1004", "8", "Rep A", "100", "10%", "10", "Y", "11/20/2026", "12/31/2026", "", "", ""]]
    sent = {}

    class Svc:
        def spreadsheets(self): return self
        def values(self): return self
        def batchUpdate(self, spreadsheetId, body):
            sent.update(body)
            return self
        def execute(self): return {}

    orig = sc.read_ledger_all
    sc.read_ledger_all = lambda s, i: (rows[0], rows)
    try:
        n = sc.realign_rep_pay_due(Svc(), "x")
    finally:
        sc.read_ledger_all = orig
    assert n == 1
    assert sent["data"] == [{"range": f"{sc.COMMISSION_LEDGER_TAB}!J2", "values": [["1/31/2027"]]}]
