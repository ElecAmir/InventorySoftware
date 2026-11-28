"""Warehouse-log categories (قطعات / پالت‌ها / پروژه‌ها) and the split project
events behind them.

The events list groups rows by a derived `kind`, so these tests pin the rules
down: a chip must never show a row from another family, and a project's BOM,
reservation and order changes must stop hiding inside «ویرایش پروژه».
"""

import main


def payload(**over):
    base = {
        "tree": [{"id": "t1", "name": "مقاومت", "parentId": None}],
        "palGroups": [{"id": "g1", "name": "قفسه بالایی", "parentId": None}],
        "pallets": [{"id": "p1", "name": "پالت A-01", "groupId": "g1"}],
        "parts": [{"id": "x1", "name": "مقاومت 10k", "qty": 5, "palletId": "p1"}],
        "projects": [{"id": "pr1", "name": "پروژه تست"}],
        "prjItems": [],
        "reservations": [],
        "batches": [],
    }
    base.update(over)
    return base


def event_map(events):
    return {action: details for action, _label, details in events}


# ---- kind classification ---------------------------------------------------

def test_kind_uses_entity_type_and_action():
    assert main._log_kind({"entityType": "parts", "action": "out"}) == "part_out"
    assert main._log_kind({"entityType": "pallets", "action": "add"}) == "pallet_add"
    assert main._log_kind({"entityType": "projects", "action": "edit"}) == "project_edit"
    assert main._log_kind({"entityType": "palGroups", "action": "add"}) == "pallet_group"
    assert main._log_kind({"entityType": "tree", "action": "delete"}) == "category"


def test_kind_prefers_the_written_action_type():
    # "add" alone cannot tell a new project from a new order; actionType can.
    row = {"actionType": "project_order_cancel", "entityType": "projects",
           "action": "cancel"}
    assert main._log_kind(row) == "project_order_cancel"


def test_kind_classifies_legacy_rows():
    # Rows written before entityType existed still carry the part id …
    assert main._log_kind({"action": "in", "partId": "x1"}) == "part_in"
    # … or a label that is unambiguous on its own.
    assert main._log_kind({"action": "add",
                           "partName": "افزودن گروهی (50 قطعه)"}) == "part_add"
    # «حذف دسته» may or may not remove parts, so it stays unclassified.
    assert main._log_kind({"action": "delete",
                           "partName": "حذف دسته «A» (1 قطعه)"}) == "other"


def test_unknown_filter_values_do_not_hide_rows():
    assert main._log_kind_matches("nonsense", {"entityType": "parts", "action": "in"})
    assert main._log_kind_matches("parts", {"entityType": "pallets", "action": "add"}) is False
    assert main._log_kind_matches("part_in", {"entityType": "parts", "action": "in"})
    assert main._log_kind_matches("part_in", {"entityType": "parts", "action": "out"}) is False
    assert main._log_kind_matches(
        "project:pr1", {"entityType": "projects", "entityId": "pr1", "action": "edit"})
    assert main._log_kind_matches(
        "project:pr1", {"entityType": "projects", "entityId": "pr2", "action": "edit"}) is False


# ---- audit diff: pallet group and project children -------------------------

def test_new_pallet_records_its_group():
    old = payload()
    new = payload()
    new["pallets"] = old["pallets"] + [{"id": "p2", "name": "پالت A-02", "groupId": "g1"}]

    details = event_map(main._inventory_audit_diff(old, new))["pallet_add"]

    assert "پالت A-02" in details
    assert "گروه پالت: قفسه بالایی" in details


def test_bom_change_gets_its_own_event():
    old = payload()
    new = payload()
    new["prjItems"] = [{"id": "i1", "prjId": "pr1", "partId": "x1", "qty": 2}]

    events = event_map(main._inventory_audit_diff(old, new))

    assert "project_bom" in events
    assert "افزودن مقاومت 10k" in events["project_bom"]
    # Nothing changed on the project row itself, so no «ویرایش پروژه» line.
    assert "project_edit" not in events


def test_reservation_reports_the_part_name_not_its_id():
    old = payload()
    new = payload()
    new["reservations"] = [{"id": "r1", "prjId": "pr1", "partId": "x1", "qty": 1,
                            "status": "active", "prodCode": "C-1"}]

    details = event_map(main._inventory_audit_diff(old, new))["project_reserve"]

    assert "افزودن مقاومت 10k" in details
    assert "x1" not in details


def test_new_and_cancelled_orders_are_named_separately():
    old = payload()
    old["batches"] = [{"id": "b1", "prjId": "pr1", "code": "B-1", "qty": 1,
                       "status": "wait"}]
    new = payload()
    new["batches"] = [{"id": "b1", "prjId": "pr1", "code": "B-1", "qty": 1,
                       "status": "canc"},
                      {"id": "b2", "prjId": "pr1", "code": "B-2", "qty": 3,
                       "status": "wait"}]

    events = event_map(main._inventory_audit_diff(old, new))

    assert "B-1" in events["project_order_cancel"]
    assert "B-2" in events["project_order_add"]
    assert "project_order_edit" not in events
