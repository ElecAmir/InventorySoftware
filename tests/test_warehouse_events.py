"""HTTP regressions: authoritative CRUD events in the warehouse history."""
import base64
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import main


@pytest.fixture()
def warehouse(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///' + str(tmp_path / 'events.db'), connect_args={'check_same_thread': False})
    monkeypatch.setattr(main, '_run_zeroconf', lambda: None)
    monkeypatch.setattr(main, 'engine', engine)
    monkeypatch.setattr(main, 'SessionLocal', sessionmaker(bind=engine))
    with TestClient(main.app) as client:
        basic = {'Authorization': 'Basic ' + base64.b64encode(b'admin:admin123').decode()}
        login = client.post('/api/login', headers=basic)
        assert login.status_code == 200
        headers = {**basic, 'X-Session-Id': login.json()['session_id']}
        lock = client.post('/api/lock/edit', headers=headers)
        assert lock.status_code == 200, lock.text
        headers['X-Edit-Token'] = lock.json()['token']
        def save(**changes):
            response = client.get('/api/state', headers=headers)
            payload = response.json()
            payload.update(changes)
            result = client.put('/api/state', json=payload, headers={**headers, 'X-State-Version': response.headers['X-State-Version']})
            assert result.status_code == 200, result.text
        yield client, headers, save
    engine.dispose()


@pytest.mark.parametrize('collection,label', [('pallets', 'پالت'), ('parts', 'قطعه'), ('projects', 'پروژه')])
def test_crud_reaches_warehouse_history(warehouse, collection, label):
    client, headers, save = warehouse
    save(**{collection: [{'id': 'one', 'name': 'اول'}]})
    save(**{collection: [{'id': 'one', 'name': 'دوم'}]})
    save(**{collection: []})
    rows = client.get('/api/logs?per_page=0', headers=headers).json()['rows']
    assert [r['action'] for r in rows] == ['delete', 'edit', 'add']
    assert all(r['user'] == 'admin' and r['ts'] and label in r['details'] for r in rows)
    assert 'اول' in rows[1]['details'] and 'دوم' in rows[1]['details']
    save()
    assert client.get('/api/logs/meta', headers=headers).json()['total'] == 3
    audit = client.get('/api/history?limit=50', headers=headers)
    assert audit.status_code == 200


def test_project_description_and_bom_changes_are_events(warehouse):
    client, headers, save = warehouse
    save(projects=[{'id': 'p', 'name': 'برد', 'description': ''}])
    save(projects=[{'id': 'p', 'name': 'برد', 'description': 'نسخه دوم'}])
    save(prjItems=[{'id': 'i', 'prjId': 'p', 'name': 'مقاومت', 'qty': 2, 'manual': True}])
    rows = client.get('/api/logs?per_page=0', headers=headers).json()['rows']
    # Newest first: the BOM line is its own event now, not an «ویرایش پروژه».
    assert [r['kind'] for r in rows] == ['project_bom', 'project_edit', 'project_add']
    assert [r['action'] for r in rows] == ['bom', 'edit', 'add']
    assert 'نسخه دوم' in rows[1]['details']
    assert 'مقاومت' in rows[0]['details']


def test_part_client_events_are_enriched_not_duplicated(warehouse):
    client, headers, save = warehouse
    save(parts=[{'id': 'x', 'name': 'قطعه', 'qty': 2}], logsAppend=[{
        'id': 'local1', 'action': 'add', 'partId': 'x', 'partName': 'قطعه', 'qty': 2,
        'user': 'forged', 'ts': '1900-01-01', 'note': 'original'}])
    save(parts=[{'id': 'x', 'name': 'قطعه', 'qty': 3}], logsAppend=[{
        'id': 'local2', 'action': 'in', 'partId': 'x', 'partName': 'قطعه', 'qty': 1}])
    rows = client.get('/api/logs?per_page=0', headers=headers).json()['rows']
    assert len(rows) == 2
    assert rows[0]['action'] == 'in' and rows[0]['qty'] == 1
    assert rows[1]['note'] == 'original'
    assert all(r['user'] == 'admin' and not r['ts'].startswith('1900') for r in rows)
    # v3.8.14: the balance travels as fields, not a struck-through
    # quantity chip inside the detail text.
    assert rows[0]['qtyBefore'] == 2 and rows[0]['qtyAfter'] == 3
    assert rows[0]['delta'] == 1
    assert '2 ← 3' not in rows[0]['details']
