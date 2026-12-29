import json
import ssl
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from assinafy import ApiError, AssinafyClient, AssinafyError
from assinafy_libreoffice.oauth import ConnectionError, OAuth
from assinafy_libreoffice.workflow import (
    Recipient,
    SendOptions,
    Workflow,
    error_message,
    validate_pdf,
    validate_request,
)
from test_oauth import CONFIG, token_response

CONTACT = "recipient" + "@" + "example.invalid"
RECIPIENT = Recipient("Test Recipient", CONTACT)
PDF = b"%PDF-1.7\nTest bytes"


@pytest.fixture
def backend(monkeypatch):
    events, records, keys = [], [], []
    doc = {"id": "doc1", "account_id": "account1", "status": "metadata_ready", "assignment": None}
    failures = {}
    signer = {"id": "signer1", "full_name": RECIPIENT.full_name, "email": CONTACT,
              "notification_methods": ["Email"]}

    def request(req):
        path = req.url.path.removeprefix("/v1/")
        events.append((req.method, path, req.content))
        keys.append((req.method, path, req.headers.get("Idempotency-Key")))
        assert req.headers["Authorization"] == "Bearer test-access"
        assert "X-Api-Key" not in req.headers
        if (req.method, path) in failures:
            problem = failures[(req.method, path)]
            if isinstance(problem, list):
                del failures[(req.method, path)]
                problem = problem[0]
            if isinstance(problem, Exception):
                raise problem
            return httpx.Response(problem, json={"status": problem})
        if path == "accounts":
            data = [{"id": "account1", "name": "Test workspace"}]
        elif path == "accounts/account1/documents":
            data = doc if req.method == "POST" else [doc]
        elif path == "documents/doc1":
            if "envelope" in doc:
                assert req.url.params["expand"] == "envelope"
            if req.method == "DELETE":
                expected = {"unassigned_only": "false" if doc["assignment"] else "true"}
                assert dict(req.url.params) == expected
            data = doc
        elif path == "documents/doc1/notification-history":
            data = doc["deliveries"]
        elif path == "documents/doc1/signer-capacities":
            data = doc["capacities"]
        elif path.endswith("/estimate-resend-cost"):
            data = {"total": 0, "has_sufficient_credits": True}
        elif path.endswith("estimate-cost"):
            data = {"has_sufficient_resources": True, "total_credits": 0}
        elif path == "accounts/account1/signers" and req.method == "GET":
            data = doc.get("contacts", [])
        elif (req.method, path) in {
            ("POST", "accounts/account1/signers"), ("PUT", "accounts/account1/signers/signer1"),
        }:
            signer.update(json.loads(req.content))
            signer.update(doc.get("normalized", {}))
            data = signer
        elif path == "documents/doc1/assignments":
            doc["assignment"] = {"id": "assignment1", "signers": [signer]}
            data = doc["assignment"]
        elif path.endswith("/download/certificated"):
            return httpx.Response(200, content=PDF)
        elif path.endswith("/resend"):
            data = {"is_sent": doc.get("is_sent", True)}
        elif path == "documents/statuses":
            data = [{"code": "metadata_ready", "deletable": True}]
        else:
            raise AssertionError((req.method, path))
        return httpx.Response(200, json={"status": 200, "data": data})

    real_http = httpx.Client

    def client(*a, **kw):
        kw["transport"] = httpx.MockTransport(request)
        return real_http(*a, **kw)

    monkeypatch.setattr(httpx, "Client", client)
    oauth = OAuth(CONFIG, lambda _: None, {**token_response(), "expires_at": time.time() + 3600})
    workflow = Workflow(oauth, lambda *a: records.append(a), AssinafyClient)
    workflow.test_keys = keys
    yield workflow, events, records, doc, failures
    oauth.close()


def test_prepare_and_send_contract(backend):
    workflow, events, records, doc, _ = backend
    prepared = workflow.prepare(PDF, "contract.pdf", [RECIPIENT])
    assert prepared["document_id"] == "doc1"
    assert records == [("doc1", "uploaded")]
    assert not any("/signers" in path or path.endswith("/assignments") for _, path, _ in events)
    upload = next(
        body for method, path, body in events if method == "POST" and path.endswith("/documents")
    )
    assert b'name="file"' in upload and PDF in upload
    workflow.send("doc1", [RECIPIENT], "Test message", max_total_credits=0)
    payload = json.loads(
        next(body for method, path, body in events if path.endswith("/assignments"))
    )
    assert payload == {
        "method": "virtual",
        "signers": [
            {
                "id": "signer1",
                "step": 1,
                "verification_method": "Email",
                "notification_methods": ["Email"],
            }
        ],
        "message": "Test message",
        "max_total_credits": 0,
    }
    assert records[-1] == ("doc1", "sent")
    assert workflow.download("doc1") == PDF
    assert workflow.resend(
        "doc1", "signer1", confirmed=doc["assignment"]["signers"][0]
    )["is_sent"]


@pytest.mark.parametrize(
    "recipient",
    [
        replace(RECIPIENT, email="invalid"),
        replace(RECIPIENT, full_name=""),
        replace(RECIPIENT, step=True),
        replace(RECIPIENT, step=0),
        replace(RECIPIENT, verification_method="DigitalCertificate"),
    ],
)
def test_invalid_contacts_fail_before_upload(backend, recipient):
    workflow, events, _, _, _ = backend
    with pytest.raises((ValueError, AssinafyError)):
        workflow.prepare(PDF, "test.pdf", [recipient])
    assert not events


def test_order_certificate_validation():
    cert = replace(RECIPIENT, government_id="10000098744", verification_method="DigitalCertificate")
    other = replace(RECIPIENT, email="second" + "@" + "example.invalid")
    with pytest.raises(ValueError):
        validate_request([cert, other])
    validate_request([cert, replace(other, step=2)])
    with pytest.raises(ValueError):
        validate_request([RECIPIENT, RECIPIENT])


@pytest.mark.parametrize("steps", [(2,), (1, 3), (10**12,)])
def test_invalid_order_fails_before_any_request(backend, steps):
    workflow, events, records, _, _ = backend
    recipients = [
        replace(RECIPIENT, email=f"recipient{index}@example.invalid", step=step)
        for index, step in enumerate(steps)
    ]
    for action in (
        lambda: workflow.prepare(PDF, "test.pdf", recipients),
        lambda: workflow.estimate("doc1", recipients),
        lambda: workflow.send("doc1", recipients, max_total_credits=0),
    ):
        with pytest.raises(ValueError, match="etapas"):
            action()
        assert not events and not records


def test_partial_failure_preserves_id(backend):
    workflow, events, records, _, failures = backend
    failures[("GET", "documents/doc1")] = 404
    with pytest.raises(AssinafyError) as exc:
        workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert exc.value.context["document_id"] == "doc1"
    assert records == [("doc1", "uploaded")]
    assert not any(method == "DELETE" for method, _, _ in events)


@pytest.mark.parametrize("status", [400, 403, 429])
def test_prepared_document_preserves_actionable_api_errors(backend, status):
    workflow, _, _, _, failures = backend
    failures[("POST", "documents/doc1/assignments/estimate-cost")] = status
    with pytest.raises(AssinafyError) as exc:
        workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert exc.value.context["document_id"] == "doc1"
    assert error_message(exc.value) == error_message(exc.value.__cause__)


def test_contact_conflict_remains_actionable(backend):
    workflow, _, _, doc, _ = backend
    doc["contacts"] = [{"id": "signer1", "full_name": "Different Name", "email": CONTACT}]
    with pytest.raises(AssinafyError) as exc:
        workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    assert "outro nome" in error_message(exc.value)


def test_unwritable_local_history_never_blocks_or_mislabels_a_send(backend):
    workflow, _, _, _, _ = backend

    def record(*_):
        raise OSError("history unavailable")

    workflow.record = record
    assert workflow.prepare(PDF, "test.pdf", [RECIPIENT])["document_id"] == "doc1"
    assert workflow.send("doc1", [RECIPIENT], max_total_credits=0)["id"] == "assignment1"
    workflow.delete("doc1", confirmed_assignment="assignment1")


@pytest.mark.parametrize("change,match", [
    ({"is_closed": True}, "encerrado"), ({"account_id": "other"}, "workspace"),
])
def test_unavailable_document_never_sends_a_reminder(backend, change, match):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    confirmed = dict(doc["assignment"]["signers"][0])
    doc.update(change)
    with pytest.raises((ValueError, ConnectionError), match=match):
        workflow.resend("doc1", "signer1", confirmed=confirmed)
    assert not any(path.endswith("/resend") for _, path, _ in events)


def test_capacities_check_the_workspace_first(backend):
    workflow, events, _, doc, _ = backend
    doc["account_id"] = "other"
    with pytest.raises(ConnectionError):
        workflow.signer_capacities("doc1", "signer1")
    assert not any("capacities" in path for _, path, _ in events)


def test_deletion_is_recorded(backend):
    workflow, _, records, _, _ = backend
    workflow.delete("doc1")
    assert records == [("doc1", "deleted")]


def test_updated_contact_must_keep_its_id(backend):
    workflow, events, _, doc, _ = backend
    doc["contacts"] = [{"id": "signer1", "full_name": RECIPIENT.full_name, "email": CONTACT}]
    doc["normalized"] = {"id": "another"}
    with pytest.raises(AssinafyError) as exc:
        workflow.send("doc1", [replace(RECIPIENT, government_id="10000098744")],
                      max_total_credits=0)
    assert "contato mudou" in error_message(exc.value)
    assert not any(path.endswith("/assignments") for _, path, _ in events)


def test_input_errors_are_actionable_before_upload(backend):
    workflow, events, _, _, _ = backend
    for recipients, expiration, expected in (
        ([replace(RECIPIENT, email="invalid")], None, "e-mail"),
        ([RECIPIENT], "not-a-date", "ISO 8601"),
    ):
        with pytest.raises(ValueError) as exc:
            workflow.prepare(PDF, "test.pdf", recipients, expires_at=expiration)
        assert expected in error_message(exc.value)
        assert not events


@pytest.mark.parametrize("path", [
    "accounts/account1/documents", "accounts/account1/signers", "documents/doc1/assignments",
])
def test_lost_creation_is_recovered_once_with_the_same_key(backend, path):
    workflow, events, _, _, failures = backend
    failures[("POST", path)] = [httpx.ReadTimeout("response lost")]
    workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert workflow.send("doc1", [RECIPIENT], max_total_credits=0)["id"] == "assignment1"
    keys = [key for method, target, key in workflow.test_keys if (method, target) == ("POST", path)]
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
    every = [key for method, _, key in workflow.test_keys if key]
    assert len(every) == 4 and len(set(every)) == 3


def test_refused_creation_is_not_repeated(backend):
    workflow, events, _, _, failures = backend
    failures[("POST", "accounts/account1/documents")] = 503
    with pytest.raises(ApiError):
        workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert sum(method == "POST" for method, _, _ in events) == 1


def test_send_reports_the_document_after_a_repeated_failure(backend):
    workflow, events, records, _, failures = backend
    failures[("POST", "documents/doc1/assignments")] = httpx.ReadTimeout("private details")
    with pytest.raises(AssinafyError) as exc:
        workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    assert exc.value.context["document_id"] == "doc1"
    assert records[-1] == ("doc1", "check_status")
    assert sum(path == "documents/doc1/assignments" for _, path, _ in events) == 2


def test_workspace_boundary_and_path_validation(backend):
    workflow, events, _, doc, _ = backend
    doc["account_id"] = "other"
    with pytest.raises(ConnectionError):
        workflow.download("doc1")
    assert not any("download" in path for _, path, _ in events)
    with pytest.raises(AssinafyError):
        workflow.document("../other")


def test_sdk_client_requires_tls_1_2_even_if_the_runtime_allows_less(monkeypatch):
    default_context = ssl.create_default_context

    def legacy_default(*args, **kwargs):
        context = default_context(*args, **kwargs)
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        return context

    monkeypatch.setattr(ssl, "create_default_context", legacy_default)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    oauth = OAuth(CONFIG, lambda _: None, {**token_response(), "expires_at": time.time() + 3600})
    with Workflow(oauth, lambda *a: None).client() as client:
        http = client.get_http_client()
        transports = [t for t in (http._transport, *http._mounts.values()) if t is not None]
        assert len(transports) >= 2
        for transport in transports:
            context = transport._pool._ssl_context
            assert context.minimum_version == ssl.TLSVersion.TLSv1_2
            assert context.verify_mode == ssl.CERT_REQUIRED
    oauth.close()


def test_connection_failures_are_reported_as_network_errors(backend):
    workflow, _, _, _, failures = backend
    failures[("GET", "accounts")] = httpx.ConnectError("[SSL: UNSUPPORTED_PROTOCOL]")
    with pytest.raises(AssinafyError) as exc:
        workflow.account_info()
    assert "TLS 1.2" in error_message(exc.value)
    assert "TLS" not in error_message(AssinafyError("x", {"document_id": "doc1"}))


def test_scope_prevents_writes(backend):
    workflow, events, _, _, _ = backend
    workflow.oauth.tokens["scope"] = "documents:read"
    with pytest.raises(ConnectionError):
        workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert not events


def test_existing_assignment_and_deletion_status(backend):
    workflow, events, _, doc, _ = backend
    doc["assignment"] = {"id": "existing"}
    with pytest.raises(ValueError, match="já tem um envio"):
        workflow.estimate("doc1", [RECIPIENT])
    assert not any(path.endswith("/estimate-cost") for _, path, _ in events)
    with pytest.raises(ValueError):
        workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    doc["status"] = "certificated"
    with pytest.raises(ValueError):
        workflow.delete("doc1", confirmed_assignment="existing")
    assert not any(method == "DELETE" for method, _, _ in events)
    doc["status"] = "metadata_ready"
    workflow.delete("doc1", confirmed_assignment="existing")
    assert any(method == "DELETE" for method, _, _ in events)


@pytest.mark.parametrize("failure", [409, httpx.ReadTimeout("response lost")])
def test_delete_is_not_replayed_after_an_uncertain_result(backend, failure):
    workflow, events, records, _, failures = backend
    failures[("DELETE", "documents/doc1")] = failure
    with pytest.raises(AssinafyError):
        workflow.delete("doc1")
    assert sum(method == "DELETE" for method, _, _ in events) == 1
    assert ("doc1", "deleted") not in records


def test_resume_estimates_existing_document_without_another_upload(backend):
    workflow, events, _, _, _ = backend
    assert workflow.estimate("doc1", [RECIPIENT])["has_sufficient_resources"]
    assert not any(path == "accounts/account1/documents" for _, path, _ in events)


def test_certificate_creates_identity_before_assignment(backend):
    workflow, events, _, _, _ = backend
    recipient = replace(
        RECIPIENT, government_id="10000098744", verification_method="DigitalCertificate"
    )
    workflow.send("doc1", [recipient], max_total_credits=0)
    creation = next(
        json.loads(body)
        for method, path, body in events
        if method == "POST" and path == "accounts/account1/signers"
    )
    assert creation["government_id"] == "10000098744"
    assert not any(method == "PUT" for method, _, _ in events)
    assignment = json.loads(events[-1][2])
    assert assignment["signers"][0]["verification_method"] == "DigitalCertificate"


def test_refreshed_scopes_checked_before_retrying_a_write(backend, monkeypatch):
    workflow, events, _, _, failures = backend
    workflow.account_info()
    failures[("POST", "accounts/account1/documents")] = 401
    access_token = workflow.oauth.access_token

    def refresh(force=False):
        if force:
            workflow.oauth.tokens["scope"] = "documents:read"
        return access_token()

    monkeypatch.setattr(workflow.oauth, "access_token", refresh)
    with pytest.raises(ConnectionError):
        workflow.prepare(PDF, "test.pdf", [RECIPIENT])
    assert sum(method == "POST" for method, _, _ in events) == 1


def test_signed_pdf_may_be_larger_than_upload_limit():
    data = b"%PDF-1.7\n" + b"x" * (25 * 1024 * 1024)
    with pytest.raises(ValueError):
        validate_pdf(data)
    validate_pdf(data, upload=False)


@pytest.mark.parametrize(
    ("method", "channel"),
    [
        ("Email", "Email"),
        ("Whatsapp", "Whatsapp"),
        ("DigitalCertificate", "Email"),
        ("DigitalCertificate", "Whatsapp"),
        ("IdDocumentFaceMatchBasic", "Email"),
        ("IdDocumentFaceMatchBasic", "Whatsapp"),
    ],
)
def test_all_signing_and_notification_payloads(backend, method, channel):
    workflow, events, _, _, _ = backend
    recipient = replace(
        RECIPIENT,
        verification_method=method,
        notification_method=channel,
        whatsapp_phone_number="+15555550100" if channel == "Whatsapp" else "",
        government_id="10000098744" if method in {
            "DigitalCertificate", "IdDocumentFaceMatchBasic"
        } else "",
    )
    workflow.estimate("doc1", [recipient])
    workflow.send("doc1", [recipient], max_total_credits=0)
    pricing = {"step": 1, "verification_method": method, "notification_methods": [channel]}
    estimate = next(json.loads(b) for _, p, b in events if p.endswith("estimate-cost"))
    assert estimate == {"method": "virtual", "signers": [pricing]}
    assignment = json.loads(events[-1][2])
    assert assignment["signers"] == [{"id": "signer1", **pricing}]
    contact = next(
        json.loads(b) for m, p, b in events
        if m == "POST" and p == "accounts/account1/signers"
    )
    if recipient.whatsapp_phone_number:
        assert contact["whatsapp_phone_number"] == recipient.whatsapp_phone_number
    if recipient.government_id:
        assert contact["government_id"] == recipient.government_id


@pytest.mark.parametrize(
    "options",
    [
        {"verification_method": "Whatsapp"},
        {"verification_method": "Email", "notification_method": "Whatsapp"},
        {"verification_method": "Whatsapp", "notification_method": "Email"},
        {"verification_method": "IdDocumentFaceMatchBasic"},
        {"notification_method": "SMS"},
        {"whatsapp_phone_number": "555-0100"},
    ],
)
def test_invalid_channels_fail_before_upload(backend, options):
    workflow, events, _, _, _ = backend
    with pytest.raises(ValueError):
        workflow.prepare(PDF, "test.pdf", [replace(RECIPIENT, **options)])
    assert not events


def test_expiration_requires_at_least_an_hour_before_upload(backend):
    workflow, events, _, _, _ = backend
    for delta in (timedelta(days=-1), timedelta(minutes=59)):
        expiration = (datetime.now(UTC) + delta).isoformat()
        with pytest.raises(ValueError, match="hora"):
            workflow.prepare(PDF, "test.pdf", [RECIPIENT], expires_at=expiration)
    assert not events


@pytest.mark.parametrize("field", ["government_id", "whatsapp_phone_number"])
def test_existing_contact_details_are_not_overwritten(backend, field):
    workflow, events, _, doc, _ = backend
    doc["contacts"] = [{
        "id": "signer1", "full_name": RECIPIENT.full_name, "email": CONTACT,
        field: "different-existing-value",
    }]
    recipient = replace(RECIPIENT, **{field: (
        "10000098744" if field == "government_id" else "+15555550100"
    )})
    with pytest.raises(AssinafyError):
        workflow.send("doc1", [recipient], max_total_credits=0)
    assert not any(m in {"POST", "PUT", "DELETE"} for m, _, _ in events)


@pytest.mark.parametrize("existing_id", [None, "100.000.987-44"])
def test_existing_contact_identity_is_completed_or_reused(backend, existing_id):
    workflow, events, _, doc, _ = backend
    doc["contacts"] = [{
        "id": "signer1", "full_name": RECIPIENT.full_name, "email": CONTACT,
        "government_id": existing_id,
    }]
    workflow.send("doc1", [replace(
        RECIPIENT, verification_method="DigitalCertificate", government_id="10000098744"
    )], max_total_credits=0)
    updates = [json.loads(b) for m, _, b in events if m == "PUT"]
    assert updates == ([{"government_id": "10000098744"}] if existing_id is None else [])
    assert not any(m == "POST" and p.endswith("/signers") for m, p, _ in events)


@pytest.mark.parametrize("method,identity", [
    ("DigitalCertificate", "garbage"), ("DigitalCertificate", "00000000000"),
    ("DigitalCertificate", "10000098745"), ("DigitalCertificate", "12.ABC.345/01DE-34"),
    ("IdDocumentFaceMatchBasic", "00000000000"),
    ("IdDocumentFaceMatchBasic", "12.ABC.345/01DE-35"),
])
def test_invalid_identity_fails_before_upload(backend, method, identity):
    workflow, events, _, _, _ = backend
    with pytest.raises(ValueError, match="CPF"):
        workflow.prepare(PDF, "test.pdf", [replace(
            RECIPIENT, verification_method=method, government_id=identity,
        )])
    assert not events


@pytest.mark.parametrize("field,value", [
    ("email", "changed@example.invalid"), ("whatsapp_phone_number", "+15555550101"),
    ("notification_methods", ["Whatsapp"]),
])
def test_resend_refuses_changed_destination(backend, field, value):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    confirmed = dict(doc["assignment"]["signers"][0])
    doc["assignment"]["signers"][0][field] = value
    with pytest.raises(ValueError, match="destinatário mudou"):
        workflow.resend("doc1", "signer1", confirmed=confirmed)
    assert not any(path.endswith("/resend") for _, path, _ in events)


def test_resend_requires_confirmed_destination(backend):
    workflow, events, _, _, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    with pytest.raises(ValueError, match="destinatário mudou"):
        workflow.resend("doc1", "signer1")
    assert not any(path.endswith("/resend") for _, path, _ in events)


@pytest.mark.parametrize("code,expected", [
    ("ContractChanged", "contrato mudou"), ("EnvelopeOpen", "envelope ainda"),
    ("DocumentNotReady", "documento não permite"), ("OtherConflict", "recurso mudou"),
    ("DocumentAssigned", "recebeu um envio"),
    ("CreditCeilingExceeded", "custo aumentou"),
    ("IdempotencyKeyInUse", "ainda processa"),
])
def test_conflicts_explain_the_affected_resource(code, expected):
    assert expected in error_message(ApiError("Conflict", 409, {"code": code}))


def test_expiration_rechecked_after_contact_resolution(backend, monkeypatch):
    workflow, events, _, _, _ = backend
    now = datetime.now(UTC)

    class Clock:
        @staticmethod
        def now(_):
            return now + timedelta(minutes=2 if any(
                path.endswith("/signers") for _, path, _ in events
            ) else 0)

        fromisoformat = datetime.fromisoformat

    monkeypatch.setattr("assinafy_libreoffice.workflow.datetime", Clock)
    with pytest.raises(AssinafyError) as exc:
        workflow.send("doc1", [RECIPIENT], max_total_credits=0,
                      expires_at=(now + timedelta(minutes=61)).isoformat())
    assert "hora" in error_message(exc.value)
    assert not any(path.endswith("/assignments") for _, path, _ in events)


def test_send_caps_spending_at_confirmed_estimate(backend):
    workflow, events, _, _, failures = backend
    failures[("POST", "documents/doc1/assignments")] = 409
    with pytest.raises(AssinafyError):
        workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    writes = [json.loads(body) for _, path, body in events if path.endswith("/assignments")]
    assert len(writes) == 1 and writes[0]["max_total_credits"] == 0


@pytest.mark.parametrize("channels", [None, [], ["SMS"], ["Email", "Whatsapp"]])
def test_resend_requires_a_known_single_channel(backend, channels):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    signer = doc["assignment"]["signers"][0]
    signer["notification_methods"] = channels
    for estimate in (True, False):
        with pytest.raises(ValueError, match="canal do convite"):
            workflow.resend("doc1", "signer1", estimate_only=estimate, confirmed=dict(signer))
    assert not any(path.endswith(("/resend", "/estimate-resend-cost")) for _, path, _ in events)


def test_delivery_history_reads_selected_signer_with_read_scope(backend):
    workflow, events, _, doc, _ = backend
    workflow.oauth.tokens["scope"] = "documents:read"
    entry = {"status": "opened", "delivered_at": "2030-01-01T12:00:00Z",
             "opened_at": "2030-01-01T12:30:00Z"}
    doc["deliveries"] = [
        {"signer_id": "other", "notification_history": []},
        {"signer_id": "signer1", "notification_history": [entry]},
    ]
    assert workflow.notification_history("doc1", "signer1") == [entry]
    assert events[-1] == ("GET", "documents/doc1/notification-history", b"")
    doc["account_id"] = "other"
    with pytest.raises(ConnectionError):
        workflow.notification_history("doc1", "signer1")
    assert events[-1][1] == "documents/doc1"


def test_delete_protects_unsent_document_and_rechecks_assignment(backend):
    workflow, events, _, doc, _ = backend
    doc["assignment"] = {"id": "new"}
    for previous in (None, "different"):
        with pytest.raises(ValueError, match="mudou"):
            workflow.delete("doc1", confirmed_assignment=previous)
    assert not any(m == "DELETE" for m, _, _ in events)
    doc["assignment"] = None
    workflow.delete("doc1")
    assert events[-1][:2] == ("DELETE", "documents/doc1")


@pytest.mark.parametrize("cost", [None, False, -1, float("inf"), float("nan")])
def test_bad_ceiling_never_writes_contacts_or_assignments(backend, cost):
    workflow, events, records, _, _ = backend
    with pytest.raises(ValueError, match="custo"):
        workflow.send("doc1", [RECIPIENT], max_total_credits=cost)
    assert not events and not records


def test_expiration_upper_bound_honors_offset(backend):
    workflow, events, _, _, _ = backend
    with pytest.raises(ValueError, match="2106"):
        workflow.prepare(PDF, "test.pdf", [RECIPIENT], expires_at="2106-02-07T03:28:16-03:00")
    assert not events
    validate_request([RECIPIENT], expires_at="2106-02-07T03:28:15-03:00")


def test_optional_identity_still_needs_valid_digits(backend):
    workflow, events, _, _, _ = backend
    with pytest.raises(ValueError, match="CPF"):
        workflow.prepare(PDF, "test.pdf", [replace(RECIPIENT, government_id="123")])
    assert not events


def test_resend_estimate_binds_destination_and_rejects_missing_phone(backend):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    signer = doc["assignment"]["signers"][0]
    confirmed, estimate = workflow.resend("doc1", "signer1", estimate_only=True)
    assert confirmed == signer and estimate["total"] == 0
    assert events[-1][1].endswith("/signers/signer1/estimate-resend-cost")
    signer["notification_methods"] = ["Whatsapp"]
    with pytest.raises(ValueError, match="WhatsApp"):
        workflow.resend("doc1", "signer1", estimate_only=True)
    signer["notification_methods"] = ["Email"]
    signer["email"] = None
    with pytest.raises(ValueError, match="e-mail"):
        workflow.resend("doc1", "signer1", estimate_only=True)
    assert not any(path.endswith("/resend") for _, path, _ in events)


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("changed", [
    {"whatsapp_phone_number": "+15555550101"}, {"email": "other@example.invalid"},
    {"government_id": None}, {"full_name": "Different Recipient"},
])
def test_contact_response_must_match_confirmation(backend, existing, changed):
    workflow, events, _, doc, _ = backend
    if existing:
        doc["contacts"] = [{"id": "signer1", "full_name": RECIPIENT.full_name, "email": CONTACT}]
    doc["normalized"] = changed
    recipient = replace(RECIPIENT, verification_method="DigitalCertificate",
                        notification_method="Whatsapp", whatsapp_phone_number="+15555550100",
                        government_id="10000098744")
    with pytest.raises(AssinafyError) as exc:
        workflow.send("doc1", [recipient], max_total_credits=1)
    assert "contato" in error_message(exc.value)
    assert not any(path.endswith("/assignments") for _, path, _ in events)


def test_api_refusals_explain_recovery():
    assert "37 segundos" in error_message(ApiError("Wait", 429, headers={"Retry-After": "37"}))
    assert "plano" in error_message(ApiError("Plan", 403, {"code": "PlanRestricted"}))
    assert "Reconecte" in error_message(ApiError("Scope", 403, {"code": "InsufficientScope"}))
    assert "e-mail" in error_message(ApiError("Invalid", 400, {"code": "InvalidEmail"}))
    assert "Reduza" in error_message(
        ApiError("Limit", 429, {"code": "FreePlanEmailLimitExceeded"}, headers={"Retry-After": "9"})
    )
    limit = {"code": "FreePlanEmailLimit"}
    assert "20 h" in error_message(ApiError("Limit", 429, limit, headers={"Retry-After": "70615"}))
    assert "mais tarde" in error_message(ApiError("Limit", 429, limit))
    assert "desativada" in error_message(
        ApiError("Member", 403, {"code": "InactiveWorkspaceMember"})
    )
    assert "Aguarde 2 minutos" in error_message(
        ApiError("Aguarde 2 minutos", 400, {"message": "Aguarde 2 minutos"})
    )
    assert "Dados recusados" in error_message(ApiError("API request failed", 400, {}))


def test_document_includes_envelope_context(backend):
    workflow, _, _, doc, _ = backend
    doc["envelope"] = {"id": "envelope1", "name": "Example"}
    assert workflow.document("doc1")["envelope"] == doc["envelope"]


def test_sequential_certificate_pricing_preserves_steps(backend):
    workflow, events, _, _, _ = backend
    certificate = replace(
        RECIPIENT, verification_method="DigitalCertificate", government_id="10000098744"
    )
    second = replace(RECIPIENT, email="next@example.invalid", step=2)
    workflow.estimate("doc1", [certificate, second])
    assert [r["step"] for r in json.loads(events[-1][2])["signers"]] == [1, 2]


@pytest.mark.parametrize("change", [
    {"id": "another"}, {"is_closed": True}, {"assignment": {}},
])
def test_unavailable_upload_cannot_create_contacts_or_invites(backend, change):
    workflow, events, records, doc, _ = backend
    doc.update(change)
    with pytest.raises((ValueError, ConnectionError)):
        workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    assert not records and all(m == "GET" for m, _, _ in events)


def test_completed_signer_cannot_receive_a_reminder(backend):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    signer, _ = workflow.resend("doc1", "signer1", estimate_only=True)
    doc["assignment"]["signers"][0]["completed"] = True
    with pytest.raises(ValueError, match="assinou"):
        workflow.resend("doc1", "signer1", confirmed=signer)
    assert not any(p.endswith("/resend") for _, p, _ in events)


@pytest.mark.parametrize("frequency", ["daily", "weekly"])
def test_dual_capacity_invitation_and_readback(backend, frequency):
    workflow, events, _, doc, _ = backend
    recipient = replace(RECIPIENT, capacities=("Party", "Witness"))
    prepared = workflow.prepare(PDF, "example.pdf", [recipient])
    price = json.loads(events[-1][2])
    assert price == {"method": "virtual", "signers": [recipient.pricing()]}
    workflow.send(prepared["document_id"], [recipient],
                  options=SendOptions(frequency, scroll=True),
                  max_total_credits=prepared["estimate"]["total_credits"])
    assert sum(p.endswith("/signers") and m == "POST" for m, p, _ in events) == 1
    body = json.loads(events[-1][2])
    assert body["reminder"] == frequency and body["require_scroll_to_end"] is True
    assert body["max_total_credits"] == 0
    assert body["signers"] == [
        {"id": "signer1", **recipient.pricing(), "sign_as": role}
        for role in recipient.capacities
    ]
    doc["capacities"] = [
        {"signer_id": "other", "sign_as": "Sign"},
        {"signer_id": "signer1", "sign_as": "Party"},
        {"signer_id": "signer1", "sign_as": "Witness"},
    ]
    workflow.oauth.tokens["scope"] = "documents:read"
    assert workflow.signer_capacities("doc1", "signer1") == ["Party", "Witness"]
    assert events[-1] == ("GET", "documents/doc1/signer-capacities", b"")
    with pytest.raises(ValueError, match="Papéis"):
        workflow.signer_capacities("doc1", "unknown")


@pytest.mark.parametrize("roles", [
    ("Missing",), ("Party", "Party"), ("Sign", "Witness", "Party"), "Sign",
])
def test_invalid_roles_fail_before_upload(backend, roles):
    workflow, events, _, _, _ = backend
    with pytest.raises(ValueError, match="papéis"):
        workflow.prepare(PDF, "example.pdf", [replace(RECIPIENT, capacities=roles)])
    assert not events


@pytest.mark.parametrize("options", [
    {"reminder": "hourly"}, {"reminder": "weekly"}, {"scroll": "false"},
    {"signature_image": 1}, {"hide_signer_count": True},
])
def test_invalid_signing_options_never_write(backend, options):
    workflow, events, _, _, _ = backend
    mobile = replace(
        RECIPIENT, verification_method="Whatsapp", whatsapp_phone_number="+15555550100"
    )
    with pytest.raises(ValueError, match="lembrete|Lembretes|ocultar"):
        workflow.send("doc1", [mobile], max_total_credits=0, options=SendOptions(**options))
    assert not events


def test_privacy_and_signature_image_are_priced_and_sent(backend):
    workflow, events, _, _, _ = backend
    options = SendOptions(signature_image=True, hide_signers=True, hide_signer_count=True)
    workflow.prepare(PDF, "example.pdf", [RECIPIENT], options=options)
    hidden = {"hide_signers": True, "hide_signer_count": True}
    assert json.loads(events[-1][2]) == {
        "method": "virtual", "signers": [RECIPIENT.pricing()], **hidden,
    }
    workflow.send("doc1", [RECIPIENT], options=options, max_total_credits=0)
    body = json.loads(events[-1][2])
    assert body.items() >= {"require_signature_image": True, **hidden}.items()
    assert not {"reminder", "require_scroll_to_end"} & body.keys()


def test_hidden_signers_refuse_certificates_before_upload(backend):
    workflow, events, _, _, _ = backend
    certificate = replace(
        RECIPIENT, verification_method="DigitalCertificate", government_id="10000098744"
    )
    with pytest.raises(ValueError, match="certificado"):
        workflow.prepare(PDF, "a.pdf", [certificate], options=SendOptions(hide_signers=True))
    assert not events


def test_resend_negative_result_is_reported_without_replay(backend):
    workflow, events, _, doc, _ = backend
    workflow.send("doc1", [RECIPIENT], max_total_credits=0)
    doc["is_sent"] = False
    with pytest.raises(ValueError, match="não confirmado"):
        workflow.resend("doc1", "signer1", confirmed=doc["assignment"]["signers"][0])
    assert sum(p.endswith("/resend") for _, p, _ in events) == 1
