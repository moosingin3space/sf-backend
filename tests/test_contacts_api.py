BASE = "/api/v1/contacts"


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "sqlite"


def test_create_contact(client, payload):
    response = client.post(BASE, json=payload)
    assert response.status_code == 201
    body = response.json()
    assert body["id"] > 0
    assert body["email"] == "ada@example.com"
    assert body["full_name"] == "Ada Lovelace"
    assert [address["type"] for address in body["addresses"]] == ["home", "work"]
    assert all(address["id"] > 0 for address in body["addresses"])
    assert body["created_at"] and body["updated_at"]


def test_create_requires_valid_email(client, payload):
    response = client.post(BASE, json={**payload, "email": "not-an-email"})
    assert response.status_code == 422


def test_create_requires_names(client, payload):
    response = client.post(BASE, json={**payload, "first_name": ""})
    assert response.status_code == 422


def test_duplicate_email_conflicts(client, payload):
    assert client.post(BASE, json=payload).status_code == 201
    response = client.post(BASE, json={**payload, "email": "ADA@example.com"})
    assert response.status_code == 409


def test_get_contact(client, payload):
    contact_id = client.post(BASE, json=payload).json()["id"]
    response = client.get(f"{BASE}/{contact_id}")
    assert response.status_code == 200
    assert response.json()["id"] == contact_id


def test_get_missing_contact_returns_404(client):
    assert client.get(f"{BASE}/9999").status_code == 404


def test_list_pagination_and_total(client, payload):
    for index in range(5):
        client.post(BASE, json={**payload, "email": f"user{index}@example.com"})

    response = client.get(BASE, params={"limit": 2, "offset": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert len(body["items"]) == 2
    assert body["limit"] == 2 and body["offset"] == 2


def test_list_eager_loads_addresses(client, payload):
    from sqlalchemy import event

    from app.database import engine

    for index in range(3):
        client.post(BASE, json={**payload, "email": f"user{index}@example.com"})

    address_queries = 0

    def count_address_queries(_conn, _cursor, statement, _parameters, _context, _many):
        nonlocal address_queries
        if statement.lstrip().lower().startswith("select") and "contact_addresses" in statement:
            address_queries += 1

    event.listen(engine, "before_cursor_execute", count_address_queries)
    try:
        response = client.get(BASE)
    finally:
        event.remove(engine, "before_cursor_execute", count_address_queries)

    assert response.status_code == 200
    assert address_queries == 1


def test_list_search(client, payload):
    client.post(BASE, json=payload)
    client.post(
        BASE,
        json={**payload, "first_name": "Grace", "last_name": "Hopper", "email": "grace@example.com", "company": "US Navy"},
    )

    hits = client.get(BASE, params={"search": "hopper"}).json()
    assert hits["total"] == 1
    assert hits["items"][0]["last_name"] == "Hopper"

    by_company = client.get(BASE, params={"search": "navy"}).json()
    assert by_company["total"] == 1

    misses = client.get(BASE, params={"search": "nobody"}).json()
    assert misses["total"] == 0


def test_list_sorting(client, payload):
    client.post(BASE, json={**payload, "last_name": "Zhang", "email": "z@example.com"})
    client.post(BASE, json={**payload, "last_name": "Adams", "email": "a@example.com"})

    names = [
        item["last_name"]
        for item in client.get(BASE, params={"sort_by": "last_name", "order": "asc"}).json()["items"]
    ]
    assert names == ["Adams", "Zhang"]


def test_list_rejects_bad_sort_field(client):
    assert client.get(BASE, params={"sort_by": "; DROP TABLE contacts"}).status_code == 422


def test_patch_updates_only_sent_fields(client, payload):
    contact_id = client.post(BASE, json=payload).json()["id"]
    response = client.patch(f"{BASE}/{contact_id}", json={"phone": "+1-000-000-0000"})
    assert response.status_code == 200
    body = response.json()
    assert body["phone"] == "+1-000-000-0000"
    assert body["first_name"] == "Ada"
    assert body["company"] == "Analytical Engines"
    assert len(body["addresses"]) == 2


def test_patch_replaces_addresses_only_when_sent(client, payload):
    created = client.post(BASE, json=payload).json()
    contact_id = created["id"]
    response = client.patch(
        f"{BASE}/{contact_id}",
        json={"addresses": [{"type": "other", "address": "PO Box 42"}]},
    )
    assert response.status_code == 200
    assert [(item["type"], item["address"]) for item in response.json()["addresses"]] == [
        ("other", "PO Box 42")
    ]
    assert response.json()["updated_at"] > created["updated_at"]

    cleared = client.patch(f"{BASE}/{contact_id}", json={"addresses": []})
    assert cleared.status_code == 200
    assert cleared.json()["addresses"] == []


def test_address_collections_are_isolated_per_contact(client, payload):
    first = client.post(BASE, json=payload).json()
    second = client.post(
        BASE,
        json={
            **payload,
            "email": "grace@example.com",
            "addresses": [{"type": "home", "address": "2 Second St"}],
        },
    ).json()

    client.patch(
        f"{BASE}/{first['id']}",
        json={"addresses": [{"type": "work", "address": "3 Updated Ave"}]},
    )

    unchanged = client.get(f"{BASE}/{second['id']}").json()
    assert [(item["type"], item["address"]) for item in unchanged["addresses"]] == [
        ("home", "2 Second St")
    ]


def test_address_validation(client, payload):
    too_many = [{"type": "home", "address": str(index)} for index in range(21)]
    assert client.post(BASE, json={**payload, "addresses": too_many}).status_code == 422
    assert client.post(
        BASE,
        json={**payload, "addresses": [{"type": "vacation", "address": "Somewhere"}]},
    ).status_code == 422
    assert client.post(
        BASE,
        json={**payload, "addresses": [{"type": "home", "address": ""}]},
    ).status_code == 422
    assert client.post(
        BASE,
        json={**payload, "addresses": [{"type": "home", "address": "   "}]},
    ).status_code == 422


def test_patch_duplicate_email_conflicts(client, payload):
    first = client.post(BASE, json=payload).json()["id"]
    client.post(BASE, json={**payload, "email": "grace@example.com"})
    response = client.patch(f"{BASE}/{first}", json={"email": "grace@example.com"})
    assert response.status_code == 409


def test_patch_same_email_is_allowed(client, payload):
    contact_id = client.post(BASE, json=payload).json()["id"]
    response = client.patch(f"{BASE}/{contact_id}", json={"email": payload["email"]})
    assert response.status_code == 200


def test_put_replaces_contact(client, payload):
    contact_id = client.post(BASE, json=payload).json()["id"]
    response = client.put(
        f"{BASE}/{contact_id}",
        json={"first_name": "Grace", "last_name": "Hopper", "email": "grace@example.com"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["full_name"] == "Grace Hopper"
    assert body["company"] is None  # omitted fields are cleared by PUT
    assert body["addresses"] == []


def test_put_missing_contact_returns_404(client):
    response = client.put(
        f"{BASE}/9999",
        json={"first_name": "A", "last_name": "B", "email": "ab@example.com"},
    )
    assert response.status_code == 404


def test_delete_contact(client, payload):
    contact_id = client.post(BASE, json=payload).json()["id"]
    assert client.delete(f"{BASE}/{contact_id}").status_code == 204
    assert client.get(f"{BASE}/{contact_id}").status_code == 404
    assert client.delete(f"{BASE}/{contact_id}").status_code == 404


def test_delete_contact_cascades_to_addresses(client, payload):
    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.models import ContactAddress

    contact_id = client.post(BASE, json=payload).json()["id"]
    assert client.delete(f"{BASE}/{contact_id}").status_code == 204
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ContactAddress)) == 0


def test_root_lists_entrypoints(client):
    body = client.get("/").json()
    assert body["contacts"] == BASE
