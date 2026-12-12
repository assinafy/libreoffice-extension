"""Assinafy document operations for the native LibreOffice UI."""

from __future__ import annotations

import hashlib
import re
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from assinafy import ApiError, AssinafyClient, AssinafyError, ValidationError
from assinafy.utils import (
    validate_credit_ceiling,
    validate_datetime,
    validate_email,
    validate_signer_methods,
)

from .oauth import UNSENT, ConnectionError
from .validation import validate_taxpayer_id


@dataclass(frozen=True)
class Recipient:
    full_name: str
    email: str
    government_id: str = ""
    verification_method: str = "Email"
    step: int = 1
    whatsapp_phone_number: str = ""
    notification_method: str = ""

    def validate(self):
        if not isinstance(self.full_name, str) or not self.full_name.strip():
            raise ValueError("Informe o nome de cada signatário.")
        if len(self.full_name) > 255:
            raise ValueError("Informe um nome e um e-mail válidos para cada signatário.")
        try:
            validate_email(self.email)
        except ValidationError as exc:
            raise ValueError("Informe um e-mail válido para cada signatário.") from exc
        try:
            validate_signer_methods(
                self.verification_method, self.pricing()["notification_methods"]
            )
        except ValidationError as exc:
            raise ValueError("Selecione métodos de verificação e notificação compatíveis.") from exc
        if not isinstance(self.whatsapp_phone_number, str) or (
            self.whatsapp_phone_number
            and not re.fullmatch(r"\+[1-9][0-9]{1,14}", self.whatsapp_phone_number)
        ):
            raise ValueError("Informe o WhatsApp no formato internacional E.164, com + e país.")
        if (
            self.pricing()["notification_methods"] == ["Whatsapp"]
            and not self.whatsapp_phone_number
        ):
            raise ValueError("A notificação por WhatsApp exige um número de telefone.")
        if isinstance(self.step, bool) or not isinstance(self.step, int) or self.step < 1:
            raise ValueError("A etapa de assinatura deve ser um inteiro positivo.")
        if not isinstance(self.government_id, str) or len(self.government_id) > 32:
            raise ValueError("CPF/CNPJ inválido.")
        if self.government_id or self.verification_method in {
            "DigitalCertificate", "IdDocumentFaceMatchBasic"
        }:
            validate_taxpayer_id(
                self.government_id, cpf_only=self.verification_method == "IdDocumentFaceMatchBasic"
            )

    def contact_changes(self, signer=None):
        """Create a contact or fill only missing details, refusing conflicting values."""
        if signer is None:
            missing = {"full_name": self.full_name.strip(), "email": self.email}
            signer = {}
        else:
            missing = {}
            if (signer.get("full_name") or "").strip() != self.full_name.strip():
                raise ValueError("O contato tem outro nome. Corrija-o na Assinafy.")
            if (signer.get("email") or "").casefold() != self.email.casefold():
                raise ValueError("O contato tem outro e-mail. Corrija-o na Assinafy.")
        for key in ("government_id", "whatsapp_phone_number"):
            value = getattr(self, key)
            if not value:
                continue
            previous = signer.get(key)
            if not previous:
                missing[key] = value
            elif re.sub(r"[.\-/\s]", "", previous).upper() != re.sub(
                r"[.\-/\s]", "", value
            ).upper():
                raise ValueError("O contato tem outro CPF/CNPJ ou WhatsApp. Corrija-o na Assinafy.")
        return missing

    def pricing(self):
        channel = self.notification_method or (
            "Whatsapp" if self.verification_method == "Whatsapp" else "Email"
        )
        return {"verification_method": self.verification_method, "notification_methods": [channel]}


def validate_request(recipients, message="", expires_at=None):
    if not recipients or len(recipients) > 100:
        raise ValueError("Informe entre 1 e 100 signatários.")
    if not isinstance(message, str) or len(message) > 2000:
        raise ValueError("A mensagem deve ter até 2000 caracteres.")
    try:
        validate_datetime(expires_at, "expires_at", allow_none=True)
    except ValidationError as exc:
        raise ValueError("Informe uma expiração ISO 8601 com fuso horário.") from exc
    if expires_at:
        expiration = datetime.fromisoformat(expires_at.replace("z", "Z"))
        if expiration < datetime.now(UTC) + timedelta(hours=1):
            raise ValueError("A expiração deve estar pelo menos uma hora no futuro.")
        if expiration > datetime.fromisoformat("2106-02-07T06:28:15Z"):
            raise ValueError("A expiração não pode ultrapassar 2106-02-07T06:28:15Z.")
    emails = set()
    for recipient in recipients:
        recipient.validate()
        email = recipient.email.casefold()
        if email in emails:
            raise ValueError("Um e-mail não pode aparecer duas vezes no mesmo envio.")
        emails.add(email)
        if (
            recipient.verification_method == "DigitalCertificate"
            and sum(r.step == recipient.step for r in recipients) != 1
        ):
            raise ValueError("Cada signatário por certificado deve estar sozinho na sua etapa.")
    steps = {recipient.step for recipient in recipients}
    if steps != set(range(1, len(steps) + 1)):
        raise ValueError("As etapas devem começar em 1 e seguir sem intervalos: 1, 2, 3…")


def validate_cost(cost):
    """Require a concrete estimate before confirmation, including a zero price."""
    try:
        validate_credit_ceiling(cost)
    except ValidationError as exc:
        raise ValueError("O custo retornado é inválido. Consulte novamente.") from exc
    if cost is None:
        raise ValueError("A API não informou o custo. Consulte novamente.")
    return cost


def validate_pdf(data, *, upload=True):
    if not isinstance(data, bytes) or not data.startswith(b"%PDF-"):
        raise ValueError("Não foi possível gerar um PDF válido.")
    if upload and len(data) > 25 * 1024 * 1024:
        raise ValueError("O PDF excede o limite de 25 MiB da Assinafy.")


def require_id(data):
    value = data.get("id") if isinstance(data, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise RuntimeError("A API não retornou um identificador válido.")
    return value


def error_message(error):
    if isinstance(error, (ConnectionError, ValueError)):
        return str(error)
    if isinstance(error, UNSENT) or isinstance(error.__cause__ or error.__context__, UNSENT):
        return (
            "Não foi possível abrir uma conexão segura (TLS 1.2 ou superior) com a Assinafy. "
            "Verifique a rede e tente novamente."
        )
    if isinstance(error, ApiError):
        code = error.code
        if error.status_code == 409:
            return {
                "ContractChanged": "O contrato mudou. Atualize e confirme novamente.",
                "DocumentAssigned": "O documento recebeu um envio. Atualize antes de excluir.",
                "EnvelopeOpen": "O envelope ainda está aberto. Consulte-o antes de excluir.",
                "DocumentNotReady": "O documento não permite esta operação. Atualize seu status.",
                "CreditCeilingExceeded": "O custo aumentou. Consulte o custo e confirme novamente.",
            }.get(code, "O recurso mudou. Atualize seu status e confirme novamente.")
        if error.status_code == 400 and error.errors:
            return "Confira os dados:\n" + "\n".join(
                f"{item.get('field') or 'Pedido'}: {item.get('message') or item.get('code', '')}"
                for item in error.errors
            )
        if error.status_code == 400 and code == "InvalidEmail":
            return "A Assinafy não conseguiu entregar mensagens a esse e-mail. Confira o endereço."
        if error.status_code == 403:
            return {
                "InsufficientScope": "Reconecte a conta e autorize as permissões solicitadas.",
                "PlanRestricted": "O plano do workspace não inclui o recurso solicitado.",
                "FreePlanSignerLimit": "O envio excede o limite de signatários do plano gratuito.",
            }.get(code, "Operação não autorizada. Confira o workspace, as permissões e o plano.")
        if error.status_code == 429 and error.retry_after is not None:
            return f"Limite de requisições atingido. Aguarde {error.retry_after} segundos."
        return {
            400: "Dados recusados. Confira destinatários, documento e permissões do plano.",
            401: "Sua autorização expirou. Reconecte a conta.",
            404: "O documento ou recurso não está disponível.",
            429: "Limite de requisições atingido. Aguarde e tente novamente.",
        }.get(
            error.status_code, "A Assinafy está indisponível. Consulte o status antes de reenviar."
        )
    if isinstance(error, AssinafyError) and error.__cause__ is not None:
        return error_message(error.__cause__)
    return "A operação não foi concluída. Consulte Envios recentes antes de tentar novamente."


class Workflow:
    def __init__(self, oauth, record, factory=AssinafyClient):
        self.oauth = oauth
        self.record = record
        self.factory = factory
        self.account = None

    def _record(self, document_id, status):
        try:
            self.record(document_id, status)
        except Exception as exc:
            raise AssinafyError(
                "Não foi possível atualizar o histórico local.", {"document_id": document_id}
            ) from exc

    def client(self, **options):
        # assinafy >= 1.9.1 requires TLS 1.2+ on its own client, proxied transports included.
        return self.factory(
            token=self.oauth.access_token(), base_url=self.oauth.config.api_url, **options
        )

    def call(self, action, *, write=False):
        with self.oauth.lock:
            for attempt in range(2):
                self.oauth.require("documents:write" if write else "documents:read")
                try:
                    if self.account is None:
                        with self.client() as client:
                            accounts = client.accounts.list()
                            if len(accounts) != 1:
                                raise ConnectionError(
                                    "A conexão deve autorizar exatamente um workspace."
                                )
                            require_id(accounts[0])
                            self.account = accounts[0]
                    with self.client(account_id=self.account["id"]) as client:
                        return action(client)
                except ApiError as exc:
                    if exc.status_code != 401 or attempt:
                        raise
                    self.oauth.access_token(force=True)
            raise ConnectionError("Não foi possível selecionar o workspace autorizado.")

    def account_info(self):
        self.call(lambda client: None)
        return self.account

    def list_documents(self, page=1, search=""):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("Página inválida.")
        return self.call(
            lambda c: c.documents.list(
                {"page": page, "per_page": 20, "search": search, "sort": "-updated_at"}
            )
        )

    def document(self, document_id):
        def get(client):
            doc = client.documents.get(document_id, expand="envelope")
            if doc.get("account_id") != self.account["id"]:
                raise ConnectionError("O documento não pertence ao workspace conectado.")
            return doc

        return self.call(get)

    def prepare(self, pdf, filename, recipients, message="", expires_at=None):
        validate_pdf(pdf)
        validate_request(recipients, message, expires_at)
        if (
            not isinstance(filename, str)
            or not filename.lower().endswith(".pdf")
            or any(c in filename for c in "/\\\r\n")
            or len(filename) > 255
        ):
            raise ValueError("Nome de arquivo PDF inválido.")
        doc = self.call(
            lambda c: c.documents.upload({"buffer": pdf, "file_name": filename}), write=True
        )
        document_id = require_id(doc)
        self._record(document_id, "uploaded")
        try:
            self.call(
                lambda c: c.documents.wait_until_ready(document_id, timeout=90, poll_interval=2)
            )
            estimate = self.estimate(document_id, recipients)
        except Exception as exc:
            raise AssinafyError(
                "Documento preservado para retomada.", {"document_id": document_id}
            ) from exc
        return {
            "document_id": document_id,
            "sha256": hashlib.sha256(pdf).hexdigest(),
            "filename": filename,
            "estimate": estimate,
        }

    def unassigned_document(self, document_id):
        doc = self.document(document_id)
        if doc.get("assignment"):
            raise ValueError(
                "Este documento já tem um envio. Atualize o status antes de continuar."
            )
        return doc

    def estimate(self, document_id, recipients):
        validate_request(recipients)
        self.unassigned_document(document_id)
        return self.call(
            lambda c: c.assignments.estimate_cost(
                document_id,
                {
                    "method": "virtual",
                    "signers": [r.pricing() for r in recipients],
                },
            ),
            write=True,
        )

    def _resolve_signer(self, recipient):
        signer = self.call(lambda c: c.signers.find_by_email(recipient.email))
        if signer:
            signer_id = require_id(signer)
            missing = recipient.contact_changes(signer)
            if not missing:
                return signer_id
            signer = self.call(lambda c: c.signers.update(signer_id, missing), write=True)
            if require_id(signer) != signer_id:
                raise ValueError("O contato mudou. Atualize e confirme novamente.")
        else:
            contact = recipient.contact_changes()
            signer = self.call(lambda c: c.signers.create(contact), write=True)
        if recipient.contact_changes(signer):
            raise ValueError("O contato não contém os dados confirmados. Confira na Assinafy.")
        return require_id(signer)

    def send(self, document_id, recipients, message="", expires_at=None, *, max_total_credits):
        validate_cost(max_total_credits)
        validate_request(recipients, message, expires_at)
        self.unassigned_document(document_id)
        self._record(document_id, "sending")
        try:
            signers = [
                {"id": self._resolve_signer(r), "step": r.step, **r.pricing()}
                for r in recipients
            ]
            payload = {
                "method": "virtual", "signers": signers, "message": message,
                "max_total_credits": max_total_credits,
            }
            if expires_at:
                payload["expires_at"] = expires_at
            validate_request(recipients, message, expires_at)
            result = self.call(lambda c: c.assignments.create(document_id, payload), write=True)
            require_id(result)
        except Exception as exc:
            with suppress(Exception):
                self.record(document_id, "check_status")
            raise AssinafyError(
                "Consulte o documento antes de reenviar.", {"document_id": document_id}
            ) from exc
        self._record(document_id, "sent")
        return result

    def download(self, document_id, artifact="certificated"):
        if artifact not in {"original", "certificated", "certificate-page", "pades", "bundle"}:
            raise ValueError("Artefato inválido.")
        self.document(document_id)
        data = self.call(lambda c: c.documents.download(document_id, artifact))
        if artifact == "bundle":
            if not data.startswith(b"PK"):
                raise ValueError("O servidor não retornou um arquivo ZIP.")
        else:
            validate_pdf(data, upload=False)
        return data

    def notification_history(self, document_id, signer_id):
        """Read delivery timestamps for the selected signer, independent of list order."""
        self.document(document_id)
        rows = self.call(lambda c: c.documents.notification_history(document_id))
        for row in rows:
            if row["signer_id"] == signer_id:
                return row["notification_history"]
        raise ValueError("O signatário não pertence mais a este envio. Atualize o documento.")

    def resend(self, document_id, signer_id, *, estimate_only=False, confirmed=None):
        """Quote the refreshed recipient or resend only to the confirmed destination."""
        doc = self.document(document_id)
        assignment = doc.get("assignment") or {}
        assignment_id = require_id(assignment)
        signer = next((s for s in assignment.get("signers", []) if s.get("id") == signer_id), None)
        if signer is None:
            raise ValueError("O signatário não pertence a este envio.")
        if signer.get("notification_methods") not in (["Email"], ["Whatsapp"]):
            raise ValueError("O canal do convite não está disponível. Atualize o documento.")
        if not estimate_only and (
            confirmed is None or any(
                signer.get(key) != confirmed.get(key)
                for key in ("id", "email", "whatsapp_phone_number", "notification_methods")
            )
        ):
            raise ValueError("O destinatário mudou. Atualize e confirme o convite novamente.")
        if signer["notification_methods"] == ["Whatsapp"]:
            if not signer.get("whatsapp_phone_number"):
                raise ValueError("Atualize o número de WhatsApp do signatário na Assinafy.")
        elif not signer.get("email"):
            raise ValueError("Atualize o e-mail do signatário na Assinafy.")
        if estimate_only:
            estimate = self.call(
                lambda c: c.assignments.estimate_resend_cost(document_id, assignment_id, signer_id),
                write=True,
            )
            return signer, estimate
        return self.call(
            lambda c: c.assignments.resend_notification(document_id, assignment_id, signer_id),
            write=True,
        )

    def list_contracts(self, page=1, search="", status=""):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("Página inválida.")
        return self.call(lambda c: c.contracts.list({
            "page": page, "per_page": 20, "search": search, "status": status or None,
            "sort": "-updated_at", "expand": "document",
        }))

    def contract(self, document_id):
        try:
            return self.call(lambda c: c.contracts.get(document_id))
        except ApiError as exc:
            if exc.status_code == 404 and exc.code == "NoContractTerms":
                return None
            raise

    def related_contract(self, document_id):
        return self.call(lambda c: c.contracts.related(document_id))

    def update_contract(self, document_id, payload):
        return self.call(lambda c: c.contracts.update(document_id, payload), write=True)

    def renew_contract(self, document_id, payload):
        return self.call(lambda c: c.contracts.renew(document_id, payload), write=True)

    def terminate_contract(self, document_id, payload):
        return self.call(lambda c: c.contracts.terminate(document_id, payload), write=True)

    def delete(self, document_id, *, confirmed_assignment=None):
        """Protect an unsent upload even if it is assigned after the last read."""
        doc = self.document(document_id)
        assignment = doc.get("assignment")
        assignment_id = require_id(assignment) if assignment is not None else None
        if assignment_id != confirmed_assignment:
            raise ValueError("O envio mudou. Atualize e confirme a exclusão novamente.")
        statuses = self.call(lambda c: c.documents.statuses())
        if not any(
            s.get("code") == doc.get("status") and s.get("deletable") is True for s in statuses
        ):
            raise ValueError("A Assinafy não permite excluir documentos neste status.")
        self.call(
            lambda c: c.documents.delete(document_id, unassigned_only=assignment is None),
            write=True,
        )
        self._record(document_id, "deleted")
