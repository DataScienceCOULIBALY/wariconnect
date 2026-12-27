"""Client minimal SasPay (agrégateur Orange Money / Moov Money).

Docs : https://docs.saspay.me/api-reference/introduction
"""
import hashlib
import hmac
import os
import time

import requests

SASPAY_SECRET_KEY     = os.environ.get('SASPAY_SECRET_KEY', '')      # sk_test_... ou sk_live_...
SASPAY_WEBHOOK_SECRET = os.environ.get('SASPAY_WEBHOOK_SECRET', '')  # signing_secret du webhook
SASPAY_API_URL        = os.environ.get('SASPAY_API_URL', '').rstrip('/') or (
    'https://sandbox-api.saspay.me/api/v1' if SASPAY_SECRET_KEY.startswith('sk_test_')
    else 'https://api.saspay.me/api/v1')
SASPAY_CUSTOMER_EMAIL = os.environ.get('SASPAY_CUSTOMER_EMAIL', 'client@nongafo.com')

ACTIF = bool(SASPAY_SECRET_KEY)
RESEAUX = {'orange_bf', 'moov_bf'}
# Orange Burkina demande un code OTP généré par le client AVANT le paiement
RESEAUX_OTP = {'orange_bf'}

STATUTS_OK    = {'SUCCESS', 'SUCCESSFUL', 'COMPLETED'}
STATUTS_ECHEC = {'FAILED', 'CANCELLED', 'CANCELED', 'EXPIRED', 'REJECTED'}


class SasPayErreur(Exception):
    def __init__(self, message, code=''):
        super().__init__(message)
        self.code = code


def _headers(idempotency_key=None):
    h = {'Authorization': f'Bearer {SASPAY_SECRET_KEY}',
         'Content-Type': 'application/json'}
    if idempotency_key:
        h['Idempotency-Key'] = idempotency_key
    return h


def _data(resp):
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if resp.status_code >= 400 or body.get('success') is False:
        # {"error": {"message", "code"}} (métier) ou {"error": {"champ": ["message"]}} (validation)
        err = body.get('error') if isinstance(body.get('error'), dict) else body
        message, code = err.get('message'), err.get('code')
        if not message:
            message = '; '.join(f'{k}: {v}' for k, v in err.items() if k not in ('success', 'code'))
        raise SasPayErreur(str(message or f'Erreur SasPay {resp.status_code}')[:500],
                           str(code or resp.status_code))
    return body.get('data', body)


# Ce que le client lit à l'écran ; le message exact de SasPay va dans les journaux
MESSAGES_CLIENT = {
    'prepayment_otp_missing': "Le code reçu par SMS manque ou n'est plus valable. Demande un nouveau code et réessaie.",
    'invalid_customer': 'Vérifie ton numéro de téléphone et réessaie.',
    'no_route_available': "Ce moyen de paiement n'est pas disponible pour le moment. Essaie l'autre opérateur ou écris-nous.",
    'invalid_method': "Ce moyen de paiement n'est pas disponible pour le moment. Essaie l'autre opérateur ou écris-nous.",
}


def message_client(erreur):
    return MESSAGES_CLIENT.get(erreur.code, "Le paiement n'a pas pu démarrer. Réessaie ou écris-nous sur WhatsApp.")


def reseaux_burkina():
    """Disponibilité de l'encaissement par réseau au Burkina, selon SasPay."""
    resp = requests.get(f'{SASPAY_API_URL}/pricing/my-rates/', headers=_headers(), timeout=20)
    data = _data(resp)
    if isinstance(data, dict):
        data = data.get('results') or data.get('rates') or []
    return {r.get('network_code'): (r.get('payin') or {}) for r in data
            if isinstance(r, dict) and r.get('country_code') == 'BF'}


def normaliser_numero(numero):
    """70000000 / 22670000000 / +22670000000 -> +22670000000"""
    chiffres = ''.join(c for c in numero if c.isdigit())
    if len(chiffres) == 8:
        chiffres = '226' + chiffres
    return '+' + chiffres


def creer_paiement(montant, numero, reseau, reference, description, otp=None, retour=None):
    """Pousse la demande de paiement sur le téléphone du client. Renvoie data (id, status...)."""
    payload = {
        'amount': f'{int(montant)}.00',
        'currency': 'XOF',
        'country': 'BF',
        'network': reseau,
        'description': description[:200],
        'customer': {
            'email': SASPAY_CUSTOMER_EMAIL,
            'first_name': 'Client',
            'last_name': 'Nongafo',
            'phone': normaliser_numero(numero),
        },
        'metadata': {'reference': reference},
    }
    if otp:
        payload['otp'] = otp
    if retour:
        payload['return_url'] = retour
    resp = requests.post(f'{SASPAY_API_URL}/payments/softpay/', json=payload,
                         headers=_headers(reference), timeout=30)
    return _data(resp)


def verifier_paiement(payment_id):
    resp = requests.get(f'{SASPAY_API_URL}/payments/{payment_id}/verify/',
                        headers=_headers(), timeout=20)
    return _data(resp)


def signature_valide(corps_brut, signature, timestamp, tolerance=300):
    """HMAC-SHA256 de "{timestamp}.{corps}" avec le signing_secret, horodatage à ±5 min."""
    if not (SASPAY_WEBHOOK_SECRET and signature and timestamp):
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance:
            return False
    except ValueError:
        return False
    message  = timestamp.encode() + b'.' + corps_brut
    attendue = hmac.new(SASPAY_WEBHOOK_SECRET.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(attendue, signature.strip().lower())
