# Déployer Wariconnect (Nongafo) sur un VPS

Testé pour Ubuntu 22.04 / 24.04. Il faut : un VPS avec accès root en SSH, et un nom de domaine.

## 1. Pointer le domaine
Chez ton registraire, crée deux enregistrements **A** : `ton-domaine.com` et `www` vers l'IP du VPS.

## 2. Installer
```bash
ssh root@IP_DU_VPS
git clone https://github.com/DataScienceCOULIBALY/wariconnect.git /srv/wariconnect
sudo bash /srv/wariconnect/deploy/installer.sh ton-domaine.com
```
Le script installe Python, Postgres, Nginx, crée la base, génère les clés secrètes dans `/srv/wariconnect/.env` et démarre le service.

**Pas encore de domaine ?** Lance `sudo bash /srv/wariconnect/deploy/installer.sh` sans argument : le site sera sur `http://IP_DU_VPS` (sans HTTPS). Relance avec le domaine plus tard.

**Serveur partagé (VPS d'un ami) :** le script n'active pas le pare-feu, ne supprime pas les autres sites Nginx et vérifie que le port 8000 est libre (sinon `PORT=8010 sudo -E bash ...`). Si un autre site répond déjà sur l'IP, il faudra un domaine pour séparer les deux.

## 3. Compléter le .env
```bash
nano /srv/wariconnect/.env      # ADMIN_PASSWORD, CLOUDINARY_URL, WHATSAPP_NUMBER
systemctl restart wariconnect
```

## 4. Activer le HTTPS
```bash
certbot --nginx -d ton-domaine.com -d www.ton-domaine.com
```

## 5. Reprendre les données de Vercel/Neon (optionnel)
```bash
pg_dump "URL_NEON" --no-owner --no-acl > sauvegarde.sql
sudo -u postgres psql wariconnect < sauvegarde.sql
```

## Mises à jour
```bash
sudo bash /srv/wariconnect/deploy/mettre_a_jour.sh
```

## Vérifier / dépanner
```bash
systemctl status wariconnect
journalctl -u wariconnect -f
```

## À savoir
- Les anciennes clés push étaient visibles dans le code : de nouvelles clés sont générées, les abonnés devront réactiver la cloche.
- Sans `ADMIN_PASSWORD` dans le .env, la connexion admin est désactivée.
- Sans `SASPAY_WEBHOOK_SECRET`, les notifications de paiement sont refusées (le site vérifie quand même le statut auprès de SasPay).

## Activer Orange Money / Moov (SasPay)
1. Dans https://app.saspay.me, récupère ta clé secrète (`sk_test_...` pour tester, `sk_live_...` en réel).
2. Crée un webhook vers `https://ton-domaine.com/paiement/webhook` avec les événements `transaction.success`, `transaction.failed`, `transaction.cancelled`, et copie son *signing secret*.
3. Dans `/srv/wariconnect/.env` : `SASPAY_SECRET_KEY=...` et `SASPAY_WEBHOOK_SECRET=...`, puis `systemctl restart wariconnect`.
4. Côté client : Orange demande un code OTP (il compose le code USSD affiché), Moov envoie une demande de confirmation sur le téléphone.
