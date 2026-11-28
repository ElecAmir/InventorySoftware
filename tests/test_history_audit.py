"""Unit tests for the state-save audit diff (_inventory_audit_diff).

These events feed the «رویدادهای انبار» list (state.logs), not the user-activity
list, so the tests pin down both the action keys and the human-readable
before → after details.
"""

import main


def base_payload():
    return {
        "tree": [{"id": "t1", "name": "مقاومت", "parentId": None}],
        "palGroups": [{"id": "g1", "name": "گروه A", "parentId": None}],
        "pallets": [{"id": "p1", "name": "پالت A-01", "groupId": "g1"}],
        "parts": [{
            "id": "x1", "name": "مقاومت 10k", "stockCode": "R-1", "qty": 5,
            "locationId": "t1", "palletId": "p1", "price": 100,
            "buyDate": "1404/05/12", "lowMin": None, "attrs": {"پکیج": "1206"},
        }],
        "projects": [],
    }


def event_map(events):
    return {action: details for action, _label, details in events}


def test_tree_changes_use_category_action():
    old = base_payload()
    new = base_payload()
    new["tree"].append({"id": "t2", "name": "خازن", "parentId": None})

    events = main._inventory_audit_diff(old, new)
    actions = [action for action, _label, _details in events]

    assert "category_add" in actions
    assert not any(action.startswith("tre_") for action in actions)


def test_edit_details_cover_inventory_fields_and_attrs():
    old = base_payload()
    new = base_payload()
    new["pallets"].append({"id": "p2", "name": "پالت A-02", "groupId": "g1"})
    new["parts"][0].update({
        "qty": 8, "price": 120, "buyDate": "1404/05/13", "lowMin": 2,
        "palletId": "p2", "attrs": {"پکیج": "0805", "تلرانس": "1%"},
    })

    details = event_map(main._inventory_audit_diff(old, new))["part_edit"]

    assert "تعداد: 5 ← 8" in details
    assert "قیمت: 100 ← 120" in details
    assert "تاریخ خرید: 1404/05/12 ← 1404/05/13" in details
    assert "حد هشدار: — ← 2" in details
    # Ids are resolved to names so the audit line is readable on its own.
    assert "پالت: پالت A-01 ← پالت A-02" in details
    assert "ویژگی پکیج: 1206 ← 0805" in details
    assert "ویژگی تلرانس: — ← 1%" in details


def test_move_category_reports_parent_name():
    old = base_payload()
    old["tree"].append({"id": "t2", "name": "خازن", "parentId": None})
    new = base_payload()
    new["tree"].append({"id": "t2", "name": "خازن", "parentId": "t1"})

    details = event_map(main._inventory_audit_diff(old, new))["category_edit"]

    assert "والد: — ← مقاومت" in details


def test_delete_and_add_are_reported():
    old = base_payload()
    new = base_payload()
    new["parts"] = []
    new["parts"].append({"id": "x2", "name": "خازن 100nF", "stockCode": "C-1", "qty": 3})

    events = main._inventory_audit_diff(old, new)
    actions = {action for action, _label, _details in events}

    assert "part_delete" in actions
    assert "part_add" in actions


def _project_with_batch(batches):
    payload = base_payload()
    payload["projects"] = [{"id": "pr1", "name": "پروژه تست"}]
    payload["prjItems"] = []
    payload["reservations"] = []
    payload["batches"] = batches
    return payload


def test_batch_snapshot_is_not_dumped_into_details():
    """A new order carries a technical partsSnapshot; it must not leak into
    the details column as a Python repr (the field is not user-facing)."""
    old = _project_with_batch([])
    new = _project_with_batch([{
        "id": "b1", "prjId": "pr1", "code": "B-1", "qty": 2, "status": "wait",
        "partsSnapshot": [{"partId": "x1", "manual": False, "name": None,
                           "code": "R-1", "qty": 1, "note": ""}],
    }])

    details = event_map(main._inventory_audit_diff(old, new))["project_order_add"]

    assert "partsSnapshot" not in details
    assert "partId" not in details
    assert "وضعیت: — ← در انتظار" in details


def test_audit_disp_never_returns_a_python_repr():
    assert main._audit_disp({"a": 1}) == '{"a":1}'
    assert main._audit_disp(["x"]) == '["x"]'
    assert main._audit_disp([]) == "—"
    assert main._audit_disp(None) == "—"


def test_empty_old_and_new_values_are_not_reported():
    """None and "" both render as "—"; that pair is not a change."""
    old = _project_with_batch([])
    new = _project_with_batch([{
        "id": "b1", "prjId": "pr1", "code": "B-1", "qty": 2, "status": "wait",
        "customer": "", "note": "",
    }])

    details = event_map(main._inventory_audit_diff(old, new))["project_order_add"]

    assert "— ← —" not in details
    assert "مشتری" not in details
    assert "کد: — ← B-1" in details
