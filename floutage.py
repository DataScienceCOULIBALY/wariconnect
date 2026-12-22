"""Floutage des visages côté serveur.

Le visiteur ne reçoit que l'image floutée : ni la photo nette, ni son adresse.
Si aucun visage n'est repéré avec certitude, toute la photo est floutée.

Détection : YuNet (modeles/yunet.onnx, OpenCV Zoo, licence MIT).
"""
import hashlib
import io
import os
from functools import lru_cache

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageOps

MODELE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'modeles', 'yunet.onnx')
LARGEUR_SORTIE = 600
TAILLE_MAX = 15 * 1024 * 1024      # octets
SEUIL_SUR = 0.75                   # il faut au moins un visage aussi certain
SEUIL_DOUTE = 0.35                 # les visages moins certains sont floutés aussi
PIXELS_VISAGE = 7                  # détails gardés sur la largeur d'un visage
COTE = 640                         # taille d'entrée du modèle


def version(url):
    """Change quand la photo ou la méthode change, pour ne pas garder l'ancienne en cache."""
    return hashlib.sha256(('visage-1|' + url).encode()).hexdigest()[:10]


@lru_cache(maxsize=1)
def _modele():
    # Chargé à la première photo seulement, pour que les pages du site démarrent vite
    import onnxruntime
    onnxruntime.disable_telemetry_events()
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    return onnxruntime.InferenceSession(MODELE, options, providers=['CPUExecutionProvider'])


def _detecter(img, cote):
    """Visages (x, y, largeur, hauteur, score), l'image étant réduite à `cote` pixels."""
    import numpy as np
    echelle = cote / max(img.size)
    petit = img.resize((max(1, round(img.width * echelle)), max(1, round(img.height * echelle))))
    toile = np.zeros((COTE, COTE, 3), np.float32)
    toile[:petit.height, :petit.width] = np.asarray(petit, np.float32)[:, :, ::-1]   # RVB -> BVR
    noms = [f'{n}_{s}' for s in (8, 16, 32) for n in ('cls', 'obj', 'bbox')]
    sorties = dict(zip(noms, _modele().run(noms, {'input': toile.transpose(2, 0, 1)[None]})))
    visages = []
    for s in (8, 16, 32):
        score = np.sqrt(np.clip(sorties[f'cls_{s}'][0, :, 0], 0, 1) * np.clip(sorties[f'obj_{s}'][0, :, 0], 0, 1))
        for i in np.flatnonzero(score >= SEUIL_DOUTE):
            dx, dy, dw, dh = sorties[f'bbox_{s}'][0, i]
            ligne, col = divmod(int(i), COTE // s)
            l, h = np.exp(dw) * s, np.exp(dh) * s
            x, y = (col + dx) * s - l / 2, (ligne + dy) * s - h / 2
            visages.append(tuple(float(v) / echelle for v in (x, y, l, h)) + (float(score[i]),))
    return visages


def trouver_visages(img):
    """Tous les visages, ou [] si aucun n'est certain."""
    try:
        _modele()
    except ImportError:            # sans détecteur : tout est flouté
        return []
    # Deux tailles : les gros plans sont mieux vus en petit
    candidats = sorted(_detecter(img, 640) + _detecter(img, 256), key=lambda v: -v[4])
    gardes = []
    for v in candidats:
        cx, cy = v[0] + v[2] / 2, v[1] + v[3] / 2
        doublon = any(g[0] < cx < g[0] + g[2] and g[1] < cy < g[1] + g[3] and v[2] <= g[2] * 1.5 for g in gardes)
        if not doublon:
            gardes.append(v)
    return gardes if gardes and gardes[0][4] >= SEUIL_SUR else []


def _flou(img, largeur_mini):
    """Réduit à quelques pixels puis agrandit : les détails sont réellement perdus."""
    mini = img.resize((max(2, largeur_mini), max(2, round(largeur_mini * img.height / img.width))), Image.Resampling.BOX)
    return mini.resize(img.size, Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(img.width / 60))


def flouter(img):
    img = ImageOps.exif_transpose(img).convert('RGB')
    if img.width > LARGEUR_SORTIE:
        img = img.resize((LARGEUR_SORTIE, max(1, round(LARGEUR_SORTIE * img.height / img.width))), Image.Resampling.LANCZOS)
    visages = trouver_visages(img)
    if not visages:
        return _flou(img, 22)
    for x, y, l, h, _ in visages:
        flou = _flou(img, round(img.width / l * PIXELS_VISAGE))
        # Ovale plus grand que le visage ; le dégradé est entièrement à l'extérieur
        bord = l * 0.12
        zone = (x - l * 0.22, y - h * 0.18, x + l * 1.22, y + h * 1.14)
        masque = Image.new('L', img.size, 0)
        ImageDraw.Draw(masque).ellipse((zone[0] - bord, zone[1] - bord, zone[2] + bord, zone[3] + bord), fill=255)
        masque = masque.filter(ImageFilter.GaussianBlur(bord / 2))
        img = Image.composite(flou, img, masque)
    return img


@lru_cache(maxsize=64)
def photo_floue(url):
    """Télécharge la photo et renvoie sa version floutée (JPEG)."""
    if not url.startswith(('https://', 'http://')):
        raise ValueError('adresse de photo invalide')
    with requests.get(url, timeout=10, stream=True) as r:
        r.raise_for_status()
        brut = r.raw.read(TAILLE_MAX + 1, decode_content=True)
    if len(brut) > TAILLE_MAX:
        raise ValueError('photo trop lourde')
    sortie = io.BytesIO()
    flouter(Image.open(io.BytesIO(brut))).save(sortie, 'JPEG', quality=82)
    return sortie.getvalue()
