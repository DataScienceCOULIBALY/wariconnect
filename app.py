import os
import re
import json
import secrets
import hmac
import hashlib
import urllib.parse
from functools import wraps
from datetime import datetime, timedelta
from werkzeug.middleware.proxy_fix import ProxyFix
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash, abort, Response
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.security import check_password_hash
from dotenv import load_dotenv
import cloudinary
import cloudinary.uploader
try:
    from pywebpush import webpush, WebPushException
    PUSH_AVAILABLE = True
except ImportError:
    PUSH_AVAILABLE = False

load_dotenv()

app = Flask(__name__)
# Derrière Nginx sur le VPS : on fait confiance à UN proxy pour l'IP et le HTTPS
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
if not os.environ.get('SECRET_KEY'):
    print('ATTENTION : SECRET_KEY absente, les sessions admin sauteront à chaque redémarrage.')
_db_url = os.environ.get('DATABASE_URL', '').replace('postgres://', 'postgresql://', 1)
try:
    import psycopg2  # noqa: F401  pilote par défaut
except ImportError:
    # Pas de psycopg2 (ex. Python récent sous Windows) : on passe sur psycopg v3
    if _db_url.startswith('postgresql://'):
        _db_url = _db_url.replace('postgresql://', 'postgresql+psycopg://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = _db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SESSION_COOKIE_SECURE']   = True
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=8)

CLOUDINARY_URL  = os.environ.get('CLOUDINARY_URL', '')
if CLOUDINARY_URL:
    cloudinary.config(cloudinary_url=CLOUDINARY_URL)

WHATSAPP_NUMBER  = os.environ.get('WHATSAPP_NUMBER', '22670000000')
ADMIN_PASSWORD   = os.environ.get('ADMIN_PASSWORD', '')   # vide = connexion admin désactivée

# ── Notifications Push (VAPID) ───────────────────────────────────────
VAPID_PUBLIC_KEY  = os.environ.get('VAPID_PUBLIC_KEY',  '').strip()
VAPID_PRIVATE_KEY = os.environ.get('VAPID_PRIVATE_KEY', '').strip()
VAPID_EMAIL       = os.environ.get('VAPID_EMAIL',       'mailto:admin@nongafo.com')
PUSH_ACTIVE       = PUSH_AVAILABLE and bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)

# Adresse publique du site (ex. https://nongafo.com)
SITE_URL = os.environ.get('SITE_URL', '').rstrip('/')

# ── Paiement Orange Money / Moov via SasPay (variables dans le .env du VPS) ──
import saspay
import lieux
import floutage
OM_ACTIVE = saspay.ACTIF
# Code USSD que le client compose pour obtenir son OTP Orange (montant inséré à la place de {montant})
OM_OTP_USSD = os.environ.get('OM_OTP_USSD', '*144*4*6*{montant}#')

db = SQLAlchemy(app)

# Affiché sur chaque profil avec photo, et avant le paiement
app.jinja_env.globals['MENTION_PHOTO'] = "Photo d'illustration"

# Ce que cherche la personne (facultatif sur chaque profil)
RELATIONS = {
    'massage':  '💆 Massage',
    'serieuse': '💍 Relation sérieuse',
    'soir':     "🌙 Plan d'un soir",
    'bavarder': '💬 Juste bavarder',
}

def lire_numero(saisie):
    """« 70 00 00 00 », « +226 70000000 »… -> « 22670000000 ». Vide si ce n'est pas un numéro."""
    n = re.sub(r'\D', '', saisie or '')
    if n.startswith('00'):
        n = n[2:]
    if len(n) == 8:
        n = '226' + n
    return n if 10 <= len(n) <= 15 else ''

def formater_numero(n):
    n = re.sub(r'\D', '', n or '')
    if len(n) == 11 and n.startswith('226'):
        return '+226 ' + ' '.join(n[i:i+2] for i in range(3, 11, 2))
    return '+' + n if n else ''

def lien_aide(message):
    """WhatsApp du propriétaire du site, pour l'aide."""
    return f"https://wa.me/{WHATSAPP_NUMBER}?text={urllib.parse.quote(message)}"

# ── Modèles ─────────────────────────────────────────────
class Produit(db.Model):
    __tablename__ = 'boutique_produit'
    id          = db.Column(db.Integer, primary_key=True)
    type        = db.Column(db.String(20), default='personne')
    nom         = db.Column(db.String(200))
    photos      = db.Column(db.Text, nullable=True)   # URLs séparées par |
    ville       = db.Column(db.String(100))
    quartier    = db.Column(db.String(100), nullable=True)
    prix        = db.Column(db.Integer)
    description = db.Column(db.Text, nullable=True)
    actif       = db.Column(db.Boolean, default=True)
    ordre       = db.Column(db.Integer, default=0)
    vues          = db.Column(db.Integer, default=0)
    cree_le       = db.Column(db.DateTime, default=datetime.utcnow)
    # Numéro de la personne (226XXXXXXXX) : c'est ce que le client paie.
    # Ne jamais l'envoyer à une page publique avant un paiement confirmé.
    whatsapp_perso= db.Column(db.String(30), nullable=True)
    relation      = db.Column(db.String(20), nullable=True)   # clé de RELATIONS, vide = non précisé
    # Profil d'exemple : affiché « EXEMPLE », jamais payable
    exemple       = db.Column(db.Boolean, default=False)

    def prix_formate(self):
        return f"{self.prix:,} FCFA".replace(",", " ")

    def numero_formate(self):
        return formater_numero(self.whatsapp_perso)

    def emoji(self):
        return {'personne': '👤', 'whatsapp': '💬', 'telegram': '✈️'}.get(self.type, '👤')

    def type_display(self):
        return {'personne': '👤 Personne', 'whatsapp': '💬 Groupe WhatsApp', 'telegram': '✈️ Groupe Telegram'}.get(self.type, self.type)

    def photo_principale(self):
        if self.photos:
            return self.photos.split('|')[0].strip()
        return None

    def liste_photos(self):
        if self.photos:
            return [p.strip() for p in self.photos.split('|') if p.strip()]
        return []

    def photos_floutees(self):
        """Adresses des photos pour les visiteurs : ne contiennent jamais l'adresse de la photo nette."""
        return [url_for('photo_profil', pk=self.id, n=i, v=floutage.version(u))
                for i, u in enumerate(self.liste_photos())]

    def est_nouveau(self):
        if self.cree_le:
            return datetime.utcnow() - self.cree_le < timedelta(days=7)
        return False


class PushSubscription(db.Model):
    __tablename__ = 'push_subscriptions'
    id       = db.Column(db.Integer, primary_key=True)
    endpoint = db.Column(db.Text, unique=True, nullable=False)
    p256dh   = db.Column(db.Text, nullable=False)
    auth     = db.Column(db.String(100), nullable=False)
    cree_le  = db.Column(db.DateTime, default=datetime.utcnow)


class TentativeLogin(db.Model):
    __tablename__ = 'tentatives_login'
    id        = db.Column(db.Integer, primary_key=True)
    ip        = db.Column(db.String(45), nullable=False)
    cree_le   = db.Column(db.DateTime, default=datetime.utcnow)


class Paiement(db.Model):
    __tablename__ = 'paiements'
    id           = db.Column(db.Integer, primary_key=True)
    profil_id    = db.Column(db.Integer, db.ForeignKey('boutique_produit.id'), nullable=False)
    numero       = db.Column(db.String(20), nullable=False)   # numéro du payeur
    montant      = db.Column(db.Integer, nullable=False)
    # en_attente | confirme | echec | expire
    statut       = db.Column(db.String(20), default='en_attente', nullable=False)
    token        = db.Column(db.String(64), unique=True, nullable=False)
    om_ref       = db.Column(db.String(100))                  # référence transaction OM
    cree_le      = db.Column(db.DateTime, default=datetime.utcnow)
    confirme_le  = db.Column(db.DateTime)
    profil       = db.relationship('Produit', backref='paiements')


class User(db.Model):
    __tablename__ = 'auth_user'
    id         = db.Column(db.Integer, primary_key=True)
    username   = db.Column(db.String(150))
    password   = db.Column(db.String(300))
    is_active  = db.Column(db.Boolean, default=True)


# ── Sécurité : headers + masquage stack ──────────────────

@app.after_request
def security_headers(response):
    response.headers['X-Frame-Options']        = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-XSS-Protection']       = '1; mode=block'
    response.headers['Referrer-Policy']        = 'no-referrer'
    response.headers['Permissions-Policy']     = 'geolocation=(), microphone=(), camera=()'
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; "
        "img-src * data: blob:; "
        "connect-src 'self'; "
        "frame-ancestors 'none';"
    )
    response.headers.pop('Server', None)
    response.headers.pop('X-Powered-By', None)
    return response


# ── Décorateur admin ─────────────────────────────────────
def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated


# ── Routes publiques ─────────────────────────────────────
@app.route('/')
def accueil():
    type_filtre = request.args.get('type', 'tous')
    recherche   = request.args.get('q', '').strip()
    ville       = lieux.cle_ville(request.args.get('ville', ''))
    quartier    = lieux.cle(request.args.get('quartier', '')) if ville else ''
    relation    = request.args.get('relation', '')
    relation    = relation if relation in RELATIONS else ''
    query = Produit.query.filter_by(actif=True)
    if type_filtre != 'tous':
        query = query.filter_by(type=type_filtre)
    if relation:
        query = query.filter_by(relation=relation)
    if recherche:
        query = query.filter(
            db.or_(
                Produit.nom.ilike(f'%{recherche}%'),
                Produit.ville.ilike(f'%{recherche}%'),
                Produit.quartier.ilike(f'%{recherche}%'),
                Produit.description.ilike(f'%{recherche}%'),
            )
        )
    # Liste villes/quartiers (comptée avant le filtre de lieu, pour garder tous les choix visibles)
    lignes = (query.with_entities(Produit.ville, Produit.quartier, db.func.count(Produit.id))
                   .group_by(Produit.ville, Produit.quartier).all())
    menu_lieux = lieux.construire_menu(lignes)
    if ville:
        # On compare sans accents ni majuscules : « ouaga » compte pour Ouagadougou
        couples = [(v, q) for v, q, _ in lignes
                   if lieux.cle_ville(v) == ville and (not quartier or lieux.cle(q) == quartier)]
        query = query.filter(db.or_(db.false(), *[
            db.and_(Produit.ville == v, Produit.quartier.is_(None) if q is None else Produit.quartier == q)
            for v, q in couples
        ]))
    produits = query.order_by(Produit.ordre.asc(), Produit.cree_le.desc()).limit(100).all()
    # Carte « Comment ça marche ? » : seulement sur la liste complète, pas dans une recherche
    guide = not (type_filtre not in ('', 'tous') or recherche or ville or quartier or relation)
    return render_template('boutique/accueil.html',
                           produits=produits,
                           type_filtre=type_filtre,
                           recherche=recherche,
                           menu_lieux=menu_lieux,
                           total_lieux=sum(n for _, _, n in lignes),
                           ville=ville,
                           quartier=quartier,
                           relation=relation,
                           relations=RELATIONS,
                           whatsapp_number=WHATSAPP_NUMBER,
                           aide_url=lien_aide("Bonjour ! J'ai besoin d'aide sur Nongafo."),
                           guide=guide,
                           om_active=OM_ACTIVE,
                           om_otp_ussd=OM_OTP_USSD,
                           vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/produit/<int:pk>')
def detail_produit(pk):
    produit = Produit.query.filter_by(id=pk, actif=True).first_or_404()
    produit.vues = (produit.vues or 0) + 1
    db.session.commit()
    message = (
        f"Bonjour ! Je souhaite rejoindre / contacter : *{produit.nom}*\n"
        f"📍 {produit.quartier or ''}, {produit.ville}\n"
        f"💰 Montant : {produit.prix_formate()}\n"
        f"Paiement : Orange Money ou Moov Money\n"
        f"Peux-tu m'aider ?"
    )
    whatsapp_url = lien_aide(message)
    similaires = Produit.query.filter_by(actif=True, type=produit.type).filter(Produit.id != pk).limit(4).all()
    return render_template('boutique/detail.html',
                           produit=produit,
                           whatsapp_url=whatsapp_url,
                           whatsapp_number=WHATSAPP_NUMBER,
                           om_active=OM_ACTIVE,
                           similaires=similaires)

@app.route('/photo/<int:pk>/<int:n>')
def photo_profil(pk, n):
    produit = Produit.query.filter_by(id=pk, actif=True).first_or_404()
    photos = produit.liste_photos()
    if n >= len(photos):
        abort(404)
    try:
        image = floutage.photo_floue(photos[n])
    except Exception as e:
        # Jamais de repli sur la photo nette
        app.logger.warning('Floutage photo %s/%s : %s', pk, n, type(e).__name__)
        abort(404)
    rep = Response(image, mimetype='image/jpeg')
    rep.headers['Cache-Control'] = 'public, max-age=86400, s-maxage=604800'
    return rep

@app.route('/vue/<int:pk>', methods=['POST'])
def incrementer_vue(pk):
    produit = Produit.query.get_or_404(pk)
    produit.vues = (produit.vues or 0) + 1
    db.session.commit()
    return jsonify({'vues': produit.vues})


# ── Routes Notifications Push ────────────────────────────

@app.route('/sw.js')
def service_worker():
    # À la racine : depuis /static/, il ne contrôlerait pas la page d'accueil
    reponse = app.send_static_file('sw.js')
    reponse.headers['Cache-Control'] = 'no-cache'
    return reponse

def send_push(sub, titre, corps):
    if not PUSH_ACTIVE:
        raise RuntimeError('Notifications push non configurées (VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY)')
    webpush(
        subscription_info={'endpoint': sub.endpoint,
                           'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
        data=json.dumps({'titre': titre, 'corps': corps, 'url': '/'}),
        vapid_private_key=VAPID_PRIVATE_KEY,
        vapid_claims={'sub': VAPID_EMAIL},
    )

@app.route('/push/subscribe', methods=['POST'])
def push_subscribe():
    data     = request.get_json(silent=True) or {}
    endpoint = data.get('endpoint')
    keys     = data.get('keys', {})
    p256dh   = keys.get('p256dh')
    auth     = keys.get('auth')
    if not all([endpoint, p256dh, auth]):
        return jsonify({'error': 'Données manquantes'}), 400
    if not PushSubscription.query.filter_by(endpoint=endpoint).first():
        db.session.add(PushSubscription(endpoint=endpoint, p256dh=p256dh, auth=auth))
        db.session.commit()
    return jsonify({'ok': True})

@app.route('/push/unsubscribe', methods=['POST'])
def push_unsubscribe():
    data = request.get_json(silent=True) or {}
    PushSubscription.query.filter_by(endpoint=data.get('endpoint', '')).delete()
    db.session.commit()
    return jsonify({'ok': True})

@app.route('/admin/push/envoyer', methods=['POST'])
@admin_required
def admin_push_envoyer():
    if not PUSH_ACTIVE:
        flash('info|Notifications push non configurées (pywebpush ou clés VAPID manquantes)')
        return redirect(url_for('admin_dashboard'))
    titre = request.form.get('titre', 'Nongafo').strip() or 'Nongafo'
    corps = request.form.get('corps', '').strip()
    if not corps:
        flash('info|Message requis')
        return redirect(url_for('admin_dashboard'))
    subs    = PushSubscription.query.all()
    envoyes = 0
    for sub in subs:
        try:
            send_push(sub, titre, corps)
            envoyes += 1
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404, 410):
                db.session.delete(sub)
        except Exception:
            pass
    db.session.commit()
    flash(f'success|Notification envoyée à {envoyes} abonné(s)')
    return redirect(url_for('admin_dashboard'))


# ── Routes Paiement Orange Money ─────────────────────────

def _appliquer_statut(paiement, statut, montant=None):
    """Met à jour le paiement selon le statut SasPay. Renvoie True si modifié."""
    statut = (statut or '').upper()
    if paiement.statut != 'en_attente':
        return False
    if statut in saspay.STATUTS_OK:
        # Sécurité : le montant payé doit couvrir le prix
        if montant is not None:
            try:
                if float(montant) < paiement.montant:
                    return False
            except (TypeError, ValueError):
                return False
        paiement.statut      = 'confirme'
        paiement.confirme_le = datetime.utcnow()
        return True
    if statut in saspay.STATUTS_ECHEC:
        paiement.statut = 'echec'
        return True
    return False


@app.route('/paiement/initier', methods=['POST'])
def paiement_initier():
    if not OM_ACTIVE:
        return jsonify({'error': 'Paiement en ligne non disponible'}), 503
    data      = request.get_json(silent=True) or {}
    profil_id = data.get('profil_id')
    numero    = ''.join(c for c in str(data.get('numero') or '') if c.isdigit() or c == '+')
    reseau    = data.get('reseau') or 'orange_bf'
    otp       = ''.join(c for c in str(data.get('otp') or '') if c.isdigit())
    if not profil_id or len(numero.lstrip('+')) < 8:
        return jsonify({'error': 'Numéro invalide'}), 400
    if reseau not in saspay.RESEAUX:
        return jsonify({'error': 'Opérateur inconnu'}), 400
    if reseau in saspay.RESEAUX_OTP and len(otp) < 4:
        return jsonify({'error': 'Code OTP Orange manquant'}), 400

    profil = Produit.query.filter_by(id=profil_id, actif=True).first()
    if not profil:
        return jsonify({'error': 'Profil introuvable'}), 404
    if profil.exemple:
        return jsonify({'error': "C'est un profil d'exemple : on ne peut pas payer."}), 403

    token    = secrets.token_urlsafe(32)
    paiement = Paiement(profil_id=profil.id, numero=numero,
                        montant=profil.prix, token=token)
    db.session.add(paiement)
    db.session.commit()

    try:
        res = saspay.creer_paiement(profil.prix, numero, reseau, reference=token,
                                    description=f'Nongafo - acces profil {profil.id}',
                                    otp=otp or None,
                                    retour=url_for('contact_paye', token=token, _external=True, _scheme='https'))
    except Exception as e:
        paiement.statut = 'echec'
        db.session.commit()
        app.logger.warning('SasPay initier (%s, %s FCFA): [%s] %s', reseau, profil.prix, getattr(e, 'code', ''), e)
        msg = saspay.message_client(e) if isinstance(e, saspay.SasPayErreur) else 'Service de paiement indisponible'
        return jsonify({'error': msg}), 502

    paiement.om_ref = str(res.get('id') or '')
    _appliquer_statut(paiement, res.get('status'))
    db.session.commit()
    # Certains opérateurs font payer sur leur propre page : le client doit y aller
    page = str(res.get('checkout_url') or '')
    return jsonify({'token': token, 'statut': paiement.statut, 'om_active': True,
                    'redirection': page if page.startswith('https://') else ''})


@app.route('/paiement/reseaux')
def paiement_reseaux():
    """Opérateurs disponibles d'après SasPay (aucun tarif ni secret renvoyé)."""
    if not OM_ACTIVE:
        return jsonify({'error': 'Paiement en ligne non disponible'}), 503
    try:
        reseaux = saspay.reseaux_burkina()
    except Exception as e:
        app.logger.warning('SasPay reseaux: [%s] %s', getattr(e, 'code', ''), e)
        return jsonify({'error': 'Indisponible'}), 502
    app.logger.warning('SasPay reseaux BF: %s', reseaux)
    rep = jsonify({'reel': saspay.SASPAY_SECRET_KEY.startswith('sk_live_'),
                   'reseaux': {k: {'disponible': bool(v.get('available')), 'code_requis': bool(v.get('otp_required')),
                                   'consigne': v.get('otp_instructions') or ''} for k, v in reseaux.items()}})
    rep.headers['Cache-Control'] = 'public, s-maxage=300'
    return rep


@app.route('/paiement/statut/<token>')
def paiement_statut(token):
    paiement = Paiement.query.filter_by(token=token).first()
    if not paiement:
        return jsonify({'error': 'Introuvable'}), 404

    if (datetime.utcnow() - paiement.cree_le).total_seconds() > 86400:
        return jsonify({'statut': 'expire'})

    # Filet de sécurité si le webhook tarde : on interroge SasPay directement
    if paiement.statut == 'en_attente' and paiement.om_ref and OM_ACTIVE:
        try:
            res = saspay.verifier_paiement(paiement.om_ref)
            montant = res.get('requested_amount') or res.get('amount')
            if _appliquer_statut(paiement, res.get('status'), montant):
                db.session.commit()
        except Exception as e:
            app.logger.info('SasPay verify: %s', e)

    return jsonify({'statut': paiement.statut})


@app.route('/contact/<token>')
def contact_paye(token):
    """Page du client : attend le paiement, puis affiche le numéro de la personne."""
    paiement = Paiement.query.filter_by(token=token).first_or_404()
    profil   = paiement.profil
    statut   = paiement.statut
    if statut == 'en_attente' and (datetime.utcnow() - paiement.cree_le).total_seconds() > 86400:
        statut = 'expire'
    numero = lire_numero(profil.whatsapp_perso) if statut == 'confirme' else ''
    bonjour = urllib.parse.quote("Bonjour ! J'ai eu ton contact sur Nongafo.")
    aide = f"Bonjour ! J'ai besoin d'aide pour mon paiement sur Nongafo ({profil.nom}, paiement n° {paiement.id})."
    page = app.make_response(render_template(
        'boutique/contact.html', statut=statut, token=token, profil=profil, numero=numero,
        numero_affiche=formater_numero(numero),
        whatsapp_url=f'https://wa.me/{numero}?text={bonjour}' if numero else '',
        aide_url=lien_aide(aide)))
    page.headers['Cache-Control'] = 'no-store'
    page.headers['X-Robots-Tag']  = 'noindex'
    return page


@app.route('/paiement/webhook', methods=['POST'])
def paiement_webhook():
    # Signature SasPay obligatoire : sans elle, n'importe qui pourrait « confirmer » un paiement
    corps = request.get_data()
    evt   = request.get_json(silent=True)
    evt   = evt if isinstance(evt, dict) else {}
    event = str(evt.get('event') or '')
    data  = evt.get('data')
    data  = data if isinstance(data, dict) else {}
    if not saspay.signature_valide(corps,
                                   request.headers.get('X-Webhook-Signature', ''),
                                   request.headers.get('X-Webhook-Timestamp', '')):
        # SasPay teste l'adresse avant de donner le secret : on répond 200 à ce test,
        # mais sans signature valable on ne traite RIEN.
        app.logger.warning('Webhook SasPay sans signature valable : event=%r, signature=%s, secret=%s', event[:40],
                           'X-Webhook-Signature' in request.headers, bool(saspay.SASPAY_WEBHOOK_SECRET))
        if not saspay.SASPAY_WEBHOOK_SECRET or not event.startswith('transaction.'):
            return jsonify({'ok': True, 'ignore': 'non signé'})
        abort(403)

    if event == 'webhook.test':
        return jsonify({'ok': True})
    if not event.startswith('transaction.'):
        return jsonify({'ok': True, 'ignore': event})

    pay_id   = str(data.get('id') or '')
    paiement = Paiement.query.filter_by(om_ref=pay_id).first() if pay_id else None
    if not paiement:
        # On répond 200 pour que SasPay ne relance pas indéfiniment
        return jsonify({'ok': True, 'inconnu': pay_id})

    statut = {'transaction.success': 'SUCCESS',
              'transaction.failed': 'FAILED',
              'transaction.cancelled': 'CANCELLED'}.get(event, data.get('status'))
    if _appliquer_statut(paiement, statut, data.get('amount')):
        db.session.commit()
    return jsonify({'ok': True})


def get_client_ip():
    # ProxyFix a déjà remplacé remote_addr par l'IP réelle transmise par Nginx
    return request.remote_addr or ''

def is_rate_limited(ip, max_attempts=5, window_minutes=15):
    cutoff = datetime.utcnow() - timedelta(minutes=window_minutes)
    count  = TentativeLogin.query.filter(
        TentativeLogin.ip == ip,
        TentativeLogin.cree_le >= cutoff
    ).count()
    return count >= max_attempts

def record_login_attempt(ip):
    db.session.add(TentativeLogin(ip=ip))
    db.session.commit()


# ── Routes Admin ─────────────────────────────────────────
@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        ip = get_client_ip()
        if is_rate_limited(ip):
            return render_template('admin/login.html', erreur=True, bloque=True)
        pwd = request.form.get('password') or ''
        if ADMIN_PASSWORD and hmac.compare_digest(pwd.encode(), ADMIN_PASSWORD.encode()):
            session.clear()
            session['admin']    = True
            session.permanent   = True
            return redirect(url_for('admin_dashboard'))
        record_login_attempt(ip)
        return render_template('admin/login.html', erreur=True, bloque=False)
    return render_template('admin/login.html', erreur=False, bloque=False)

@app.route('/admin/logout')
def admin_logout():
    session.pop('admin', None)
    return redirect(url_for('admin_login'))

@app.route('/admin')
@admin_required
def admin_dashboard():
    produits   = Produit.query.order_by(Produit.ordre, Produit.cree_le.desc()).all()
    total      = Produit.query.count()
    actifs     = Produit.query.filter_by(actif=True).count()
    total_vues = db.session.query(db.func.sum(Produit.vues)).scalar() or 0
    return render_template('admin/dashboard.html',
                           produits=produits, total=total,
                           actifs=actifs, total_vues=total_vues)

def relation_formulaire():
    r = request.form.get('relation', '')
    return r if r in RELATIONS else None

def numero_formulaire(ancien=None):
    """Numéro de la personne. Une saisie incorrecte est signalée et ne remplace pas l'ancien numéro."""
    saisie = request.form.get('whatsapp_perso', '').strip()
    if not saisie:
        return None
    numero = lire_numero(saisie)
    if not numero:
        flash("info|Le numéro de la personne n'est pas correct, il n'a pas été enregistré.")
        return ancien
    return numero

def lieux_formulaire():
    """Même liste de villes/quartiers que l'accueil, quartiers par ordre alphabétique."""
    lignes = (db.session.query(Produit.ville, Produit.quartier, db.func.count(Produit.id))
              .group_by(Produit.ville, Produit.quartier).all())
    menu = lieux.construire_menu(lignes)
    for v in menu:
        v['quartiers'].sort(key=lambda q: q['cle'])
    return menu

@app.route('/admin/produit/nouveau', methods=['GET', 'POST'])
@admin_required
def admin_nouveau():
    if request.method == 'POST':
        photos_raw = request.form.get('photos', '')
        produit = Produit(
            type           = request.form.get('type', 'personne'),
            nom            = request.form.get('nom', ''),
            photos         = photos_raw or None,
            ville          = request.form.get('ville', ''),
            quartier       = request.form.get('quartier', '') or None,
            prix           = int(request.form.get('prix', 0)),
            description    = request.form.get('description', '') or None,
            actif          = request.form.get('actif') == 'on',
            ordre          = int(request.form.get('ordre', 0)),
            cree_le        = datetime.utcnow(),
            whatsapp_perso = numero_formulaire(),
            relation       = relation_formulaire(),
            exemple        = request.form.get('exemple') == 'on',
        )
        db.session.add(produit)
        db.session.commit()
        flash('success|Produit ajouté avec succès !')
        return redirect(url_for('admin_dashboard'))
    return render_template('admin/form.html', produit=None, titre='Nouveau produit',
                           relations=RELATIONS, menu_lieux=lieux_formulaire(), ville_cle='', quartier_cle='')

@app.route('/admin/produit/<int:pk>/modifier', methods=['GET', 'POST'])
@admin_required
def admin_modifier(pk):
    produit = Produit.query.get_or_404(pk)
    if request.method == 'POST':
        produit.type           = request.form.get('type', 'personne')
        produit.nom            = request.form.get('nom', '')
        produit.photos         = request.form.get('photos', '') or None
        produit.ville          = request.form.get('ville', '')
        produit.quartier       = request.form.get('quartier', '') or None
        produit.prix           = int(request.form.get('prix', 0))
        produit.description    = request.form.get('description', '') or None
        produit.actif          = request.form.get('actif') == 'on'
        produit.ordre          = int(request.form.get('ordre', 0))
        produit.whatsapp_perso = numero_formulaire(produit.whatsapp_perso)
        produit.relation       = relation_formulaire()
        produit.exemple        = request.form.get('exemple') == 'on'
        db.session.commit()
        flash('success|Produit modifié avec succès !')
        return redirect(url_for('admin_dashboard'))
    return render_template('admin/form.html', produit=produit, titre='Modifier le produit',
                           relations=RELATIONS, menu_lieux=lieux_formulaire(),
                           ville_cle=lieux.cle_ville(produit.ville), quartier_cle=lieux.cle(produit.quartier))

@app.route('/admin/produit/<int:pk>/supprimer', methods=['POST'])
@admin_required
def admin_supprimer(pk):
    produit = Produit.query.get_or_404(pk)
    db.session.delete(produit)
    db.session.commit()
    flash('info|Produit supprimé.')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/upload-photo', methods=['POST'])
@admin_required
def admin_upload_photo():
    if not CLOUDINARY_URL:
        return jsonify({'error': 'Cloudinary non configuré'}), 500
    f = request.files.get('file')
    if not f:
        return jsonify({'error': 'Aucun fichier'}), 400
    try:
        result = cloudinary.uploader.upload(f, folder='wariconnect', transformation=[
            {'width': 800, 'height': 1200, 'crop': 'limit', 'quality': 'auto'}
        ])
        return jsonify({'url': result['secure_url']})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/admin/produit/<int:pk>/toggle', methods=['POST'])
@admin_required
def admin_toggle(pk):
    produit = Produit.query.get_or_404(pk)
    produit.actif = not produit.actif
    db.session.commit()
    return jsonify({'actif': produit.actif})


def migrate_db():
    with app.app_context():
        # Base neuve sur le VPS : crée les tables manquantes (ne touche pas aux existantes)
        db.create_all()
        with db.engine.connect() as conn:
            try:
                conn.execute(text('ALTER TABLE boutique_produit ADD COLUMN IF NOT EXISTS whatsapp_perso VARCHAR(30)'))
                conn.commit()
            except Exception:
                pass
            try:
                conn.execute(text('ALTER TABLE boutique_produit ADD COLUMN IF NOT EXISTS relation VARCHAR(20)'))
                conn.commit()
            except Exception:
                pass
            try:
                conn.execute(text('ALTER TABLE boutique_produit ADD COLUMN IF NOT EXISTS exemple BOOLEAN DEFAULT FALSE'))
                conn.commit()
            except Exception:
                pass
            try:
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS tentatives_login (
                        id      SERIAL PRIMARY KEY,
                        ip      VARCHAR(45) NOT NULL,
                        cree_le TIMESTAMP DEFAULT NOW()
                    )
                '''))
                conn.commit()
            except Exception:
                pass
            try:
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS paiements (
                        id           SERIAL PRIMARY KEY,
                        profil_id    INTEGER NOT NULL REFERENCES boutique_produit(id),
                        numero       VARCHAR(20) NOT NULL,
                        montant      INTEGER NOT NULL,
                        statut       VARCHAR(20) NOT NULL DEFAULT \'en_attente\',
                        token        VARCHAR(64) NOT NULL UNIQUE,
                        om_ref       VARCHAR(100),
                        cree_le      TIMESTAMP DEFAULT NOW(),
                        confirme_le  TIMESTAMP
                    )
                '''))
                conn.commit()
            except Exception:
                pass
            try:
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS push_subscriptions (
                        id        SERIAL PRIMARY KEY,
                        endpoint  TEXT NOT NULL UNIQUE,
                        p256dh    TEXT NOT NULL,
                        auth      TEXT NOT NULL,
                        cree_le   TIMESTAMP DEFAULT NOW()
                    )
                '''))
                conn.commit()
            except Exception:
                pass

migrate_db()

if __name__ == '__main__':
    app.run(debug=os.environ.get('DEBUG', 'False').lower() == 'true')
