"""Lot 8 du dossier d'améliorations : webhook Stripe signé, testé pour paiement réussi, échoué,
résiliation, remboursement et événement reçu deux fois."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from clipper import accounts, billing, webhook
from clipper.web import app as webapp

SECRET = "whsec_test_123"


def sub(sid="sub_1", status="active", customer="cus_1"):
    return {"id": sid, "customer": customer, "status": status, "cancel_at_period_end": False,
            "current_period_end": int(time.time()) + 86400 * 30,
            "items": {"data": [{"price": {"lookup_key": "clipper_essentiel_month", "recurring": {"interval": "month"}},
                                "current_period_end": int(time.time()) + 86400 * 30}]}}


def test_signature_verifiee():
    body = b'{"id":"evt_1","type":"invoice.paid"}'
    assert webhook.verify(body, webhook.sign(body, SECRET), SECRET)["id"] == "evt_1"
    with pytest.raises(webhook.SignatureError):
        webhook.verify(body, webhook.sign(body, "whsec_autre"), SECRET)
    with pytest.raises(webhook.SignatureError):
        webhook.verify(body, webhook.sign(body, SECRET, at=int(time.time()) - 3600), SECRET)  # rejoué plus tard
    with pytest.raises(webhook.SignatureError):
        webhook.verify(body + b" ", webhook.sign(body, SECRET), SECRET)  # corps modifié
    with pytest.raises(webhook.SignatureError):
        webhook.verify(body, None, SECRET)


@pytest.fixture
def site(cfg, db, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    stripe = {"subs": {"sub_1": sub()}, "calls": []}

    def fake(method, path, data=None):
        stripe["calls"].append((method, path))
        if path.startswith("/subscriptions/"):
            return stripe["subs"][path.split("/")[-1]]
        if path.startswith("/checkout/sessions/"):
            return {"id": path.split("/")[-1], "client_reference_id": str(stripe["uid"]),
                    "subscription": stripe["subs"]["sub_1"], "metadata": {}}
        return {}

    monkeypatch.setattr(billing, "stripe_request", fake)
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    stripe["uid"] = accounts.create_user(db, "paye@exemple.fr", "motdepasse1")
    return client, stripe


def send(client, event):
    body = json.dumps(event).encode()
    return client.post("/stripe/webhook", content=body, headers={"Stripe-Signature": webhook.sign(body, SECRET),
                                                                 "Content-Type": "application/json"})


def test_paiement_reussi_puis_doublon(site, db):
    client, stripe = site
    ev = {"id": "evt_checkout", "type": "checkout.session.completed",
          "data": {"object": {"id": "cs_1", "mode": "subscription", "client_reference_id": str(stripe["uid"])}}}
    r = send(client, ev)
    assert r.status_code == 200 and r.json()["result"].startswith("abonnement activé")
    u = db.user(stripe["uid"])
    assert u["sub_status"] == "active" and u["stripe_sub"] == "sub_1" and accounts.is_active(u)
    calls = len(stripe["calls"])
    assert send(client, ev).json()["result"] == "doublon"  # Stripe renvoie le même événement
    assert len(stripe["calls"]) == calls                  # rien n'est refait


def test_paiement_echoue_resiliation_et_remboursement(site, db):
    client, stripe = site
    db.update_user(stripe["uid"], stripe_sub="sub_1", stripe_customer="cus_1", sub_status="active")
    stripe["subs"]["sub_1"] = sub(status="past_due")
    r = send(client, {"id": "evt_fail", "type": "invoice.payment_failed",
                      "data": {"object": {"subscription": "sub_1", "customer": "cus_1"}}})
    assert r.json()["result"].startswith("paiement refusé")
    assert db.user(stripe["uid"])["sub_status"] == "past_due"
    stripe["subs"]["sub_1"] = sub(status="canceled")
    r = send(client, {"id": "evt_del", "type": "customer.subscription.deleted",
                      "data": {"object": {"id": "sub_1", "customer": "cus_1", "status": "canceled"}}})
    assert "canceled" in r.json()["result"] and not accounts.is_active(db.user(stripe["uid"]))
    r = send(client, {"id": "evt_ref", "type": "charge.refunded", "data": {"object": {"customer": "cus_1"}}})
    assert r.json()["result"] == "remboursement noté"
    assert send(client, {"id": "evt_x", "type": "customer.created", "data": {"object": {}}}).json()["result"] == "ignoré"


def test_corps_non_signe_refuse_et_webhook_facultatif(site, monkeypatch, db):
    client, stripe = site
    body = json.dumps({"id": "evt_pirate", "type": "checkout.session.completed",
                       "data": {"object": {"id": "cs_x", "mode": "subscription",
                                           "client_reference_id": str(stripe["uid"])}}}).encode()
    r = client.post("/stripe/webhook", content=body, headers={"Stripe-Signature": "t=1,v1=faux"})
    assert r.status_code == 400 and not accounts.is_active(db.user(stripe["uid"]))
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET")
    assert client.post("/stripe/webhook", content=body).status_code == 404
