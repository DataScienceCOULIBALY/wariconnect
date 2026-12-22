"""Villes et quartiers proposés dans la liste à gauche de la page d'accueil.

Les villes et quartiers saisis dans les profils s'ajoutent tout seuls à la liste.
Pour proposer un quartier même sans profil, l'ajouter dans LIEUX.
"""
import unicodedata

LIEUX = {
    'Ouagadougou': ['Ouaga 2000', 'Gounghin', 'Pissy', 'Tampouy', 'Wemtenga', 'Tanghin',
                    'Karpala', 'Dassasgo', 'Cissin', 'Zogona', 'Somgandé', 'Larlé'],
    'Bobo-Dioulasso': ['Sarfalao', 'Bolomakoté', 'Accart-ville', 'Bindougousso',
                       'Colsama', 'Dogona'],
}

# Autres façons d'écrire une ville dans les profils
ALIAS_VILLES = {'ouaga': 'Ouagadougou', 'bobo': 'Bobo-Dioulasso'}


def cle(nom):
    """Clé de comparaison : sans accents, majuscules, tirets ni espaces en trop."""
    s = unicodedata.normalize('NFKD', nom or '')
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(s.casefold().replace('-', ' ').split())


_VILLES = {cle(v): v for v in LIEUX}
_VILLES.update(ALIAS_VILLES)


def cle_ville(nom):
    return cle(_VILLES.get(cle(nom), nom))


def _affichage(nom):
    nom = ' '.join(nom.split())
    return nom[:1].upper() + nom[1:]


def construire_menu(lignes):
    """lignes : (ville, quartier, nombre de profils). Renvoie la liste des villes à afficher."""
    menu = {}

    def ville_menu(nom):
        nom = _VILLES.get(cle(nom), nom)
        return menu.setdefault(cle(nom), {'nom': _affichage(nom), 'total': 0, 'quartiers': {}})

    for v, quartiers in LIEUX.items():
        for q in quartiers:
            ville_menu(v)['quartiers'][cle(q)] = {'nom': q, 'total': 0}

    for ville, quartier, nb in lignes:
        if not cle(ville):
            continue
        entree = ville_menu(ville)
        entree['total'] += nb
        if cle(quartier):
            q = entree['quartiers'].setdefault(cle(quartier), {'nom': _affichage(quartier), 'total': 0})
            q['total'] += nb

    resultat = []
    for k, v in menu.items():
        # Quartiers avec des profils d'abord, puis ordre alphabétique
        quartiers = sorted(v['quartiers'].items(), key=lambda e: (e[1]['total'] == 0, e[0]))
        resultat.append({'cle': k, 'nom': v['nom'], 'total': v['total'],
                         'quartiers': [dict(q, cle=kq) for kq, q in quartiers]})
    # Villes de LIEUX en tête (dans leur ordre), les autres ensuite par ordre alphabétique
    ordre = [cle(v) for v in LIEUX]
    resultat.sort(key=lambda v: (ordre.index(v['cle']) if v['cle'] in ordre else len(ordre), v['cle']))
    return resultat
