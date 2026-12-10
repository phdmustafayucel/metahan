# Meta HAN

*Hybrid Arrays for Nanophotonics* · © 2026 Mustafa Yücel

Logiciel de dessin de métasurfaces, de simulation RCWA et de génération de fichiers GPF
(moteur Python : `gpfgen`). À l'ouverture, le logo tourne quelques instants avec le nom, puis
le logiciel s'affiche.

Génère des fichiers GPF pour le Raith EBPG à partir de géométrie Python ou d'un GDS/OASIS,
avec une interface graphique locale.

Fichiers, tous dans le même dossier : `gpfgen.py` (fracturation et écriture du GPF),
`gdsdesign.py` (dessin et export GDS), `phasefunc.py` (fonctions optiques),
`rcwa.py` (moteur RCWA), `materials.py` (indices des matériaux), `simulate.py` (simulations),
`gpfgen_app.py` et `gpfgen_ui.html` (interface), `gpupack.py` et `gpupack.json` (module GPU
téléchargé à la demande), `metahan.py` (fenêtre), `metahan_setup.py`, `setup_ui.html` et
`winstall.py` (installateur Windows), `example_metalens.py`.

    pip install numpy "shapely>=2.1" gdstk matplotlib

## Installation (Windows)

`MetaHAN_Setup.exe` (environ 40 Mo) installe Meta HAN pour l'utilisateur courant, sans droits
d'administrateur, dans `%LOCALAPPDATA%\Programs\Meta HAN`. Il demande :

- le dossier d'installation et un raccourci sur le bureau (le menu Démarrer est toujours ajouté) ;
- **le calcul des simulations** : *processeur seulement*, ou *processeur + carte graphique NVIDIA*.
  Rien n'est présélectionné. L'option GPU est grisée sans carte NVIDIA, ou si le pilote est
  antérieur à 528.33 (le message dit de le mettre à jour).

Avec le GPU, l'installateur télécharge une fois le **module GPU** : PyTorch 2.14.1 avec CUDA 12.6,
2,6 Go depuis download.pytorch.org et pypi.org, environ 4,2 Go sur le disque, dans
`~/.gpfgen/gpu`. Comme pour l'option GPU d'un logiciel de rendu 3D, il n'y a rien d'autre à
installer : pas de Python ni de boîte à outils CUDA, seulement le pilote NVIDIA, puisque les
bibliothèques CUDA sont dans le module.

- Les fichiers sont figés dans `gpupack.json` (adresse, taille, empreinte SHA-256), et chacun est
  vérifié.
- Un téléchargement interrompu reprend là où il s'est arrêté.
- « Continuer sans GPU » installe quand même Meta HAN.
- À la fin, l'installateur lance `MetaHAN.exe --gpu-check` pour vérifier que le programme installé
  voit la carte et calcule dessus, puis règle Meta HAN sur la carte graphique en simple précision.

Le module s'installe ou se retire aussi plus tard dans les **Réglages** de Meta HAN, avec une
barre de progression, sans réinstaller le logiciel.

Pour désinstaller : *Paramètres, Applications, Applications installées, Meta HAN*, ou
`MetaHAN.exe --uninstall`. Les raccourcis, l'entrée Windows, le programme et le module GPU sont
supprimés ; les dessins, la bibliothèque et les réglages (`~/.gpfgen`) sont conservés.

`MetaHAN.exe` seul (environ 28 Mo) marche aussi sans installation : le module GPU s'installe
alors depuis les Réglages.

## Langue et réglages

L'interface est en anglais ; les drapeaux en haut à gauche passent de l'anglais au français.
Le bouton à côté des drapeaux ouvre les **Réglages** : langue, processeur ou carte graphique pour
les simulations, simple ou double précision sur la carte graphique, nombre de cœurs, nombre
d'ordres de Fourier par défaut. Tout est gardé dans `~/.gpfgen/settings.json`. Les textes sont écrits en français dans
`gpfgen_ui.html` et traduits à l'affichage par le dictionnaire `EN` du même fichier.

## Mode Dessiner

Dessine une puce ou un wafer de métasurfaces et l'exporte en GDS, ou directement en GPF.

1. **Projet et substrat** : puce (formats courants ou sur mesure) ou wafer de 2 à 8 pouces,
   avec la marge au bord affichée en pointillés.
2. **Cadres** : choisir rectangle, carré, cercle ou ellipse, puis le tracer à la souris.
   Glisser pour déplacer, poignées pour redimensionner, valeurs exactes dans le panneau.
3. **Réseau** : carré, rectangulaire, hexagonal ou oblique, avec décalage. Remplissage :
   atomes entièrement dans le cadre, ou centre de la cellule dans le cadre.
4. **Cellule unité** : un ou plusieurs méta-atomes (ellipse, cercle, rectangle, carré, croix,
   anneau, anneau fendu, polygone régulier), chacun avec taille, position, orientation,
   couche et type de données GDS. Les atomes se déplacent à la souris dans l'éditeur de
   cellule. Outil d'écart bord à bord entre deux atomes (ligne des centres, x ou y).
   Option avancée **sérifs aux coins** (rectangle, carré, croix, polygone) : un carré de côté
   choisi est ajouté sur chaque coin saillant, centré sur le coin ou décalé vers l'extérieur,
   pour compenser l'arrondi des coins à l'exposition. Pour la croix, une encoche peut aussi
   être retirée à chaque coin rentrant. Champs du .json : `serif`, `serif_o`, `notch`,
   `notch_o` (en µm). Le côté du sérif peut varier dans les copies en série.
5. **Disposition** : plusieurs métasurfaces sélectionnées (Maj + clic) s'alignent et
   s'espacent bord à bord d'une valeur donnée. Copies en série avec un paramètre qui varie
   (taille d'un atome, orientation, pas, dose), pratique pour les balayages.
6. **Contrôles en direct** : nombre d'atomes, taux de remplissage, écart avec la cellule
   voisine, partie la plus fine, atomes qui se chevauchent, cadre hors de la zone utile,
   cadres qui se recouvrent.
7. **Bibliothèque** : métasurfaces et méta-atomes enregistrés dans `~/.gpfgen/library.json`,
   réutilisables d'un projet à l'autre ; export et import en `.json`.
8. **Export** : GDS complet ou d'une seule métasurface (chaque métasurface est un tableau
   de références de sa cellule, donc un fichier de quelques dizaines de ko), ou GPF direct
   avec les réglages d'écriture du mode Fracturer et une dose par métasurface.

Repères magnétiques, comme dans PowerPoint : en déplaçant ou en redimensionnant un cadre, il
s'aimante au centre de la puce, à ses bords et à sa marge, et aux bords et centres des autres
métasurfaces ; une ligne montre l'alignement et des étiquettes donnent la distance aux cadres
voisins. Même chose pour les atomes dans l'éditeur de cellule (centre de la cellule, centres et
bords des autres atomes). Alt pendant le glissement, ou la case « Repères », pour les ignorer.
Barre d'alignement au-dessus du dessin dès qu'une métasurface est choisie : centrer sur la puce,
aligner (2 ou plus), répartir à écarts égaux (3 ou plus). En bas à droite : zoom avant, zoom
arrière et retour à la vue initiale (aussi touche 0).

Étiquettes (nom sous chaque métasurface) en police à pixels faite de rectangles, et croix
d'alignement en option. Annuler et rétablir : Ctrl+Z, Ctrl+Maj+Z. Suppr efface la
sélection, les flèches la déplacent de 1 µm (10 µm avec Maj).

**Sauvegarde automatique** : le dessin en cours est enregistré dans `~/.gpfgen/autosave.json` et
retrouvé au lancement suivant. Celui de la session précédente reste dans
`autosave_precedent.json`, qui s'ouvre comme un projet.

**Rotation** : poignée ronde au-dessus du cadre (Maj : par 15°) ou champ Rotation de l'étape 2,
pour tourner cadre, réseau et atomes ensemble. À l'étape 3, la rotation du réseau tourne les
atomes sans tourner le cadre.

**Test de dose** (étape 5) : grille de petits cadres étiquetés, une dose par ligne et une valeur
d'un paramètre par colonne.

### Fonctions optiques (étape 5)

Lentille, déflecteur, vortex, axicon ou hologramme d'une image. La phase est obtenue :

* par l'**orientation** des atomes (phase géométrique, en lumière circulaire) : les atomes doivent
  être allongés, et l'efficacité dépend de leur conversion de polarisation (calculée par le mode
  Simuler) ;
* par la **taille** d'un atome, lue dans une table de simulation (CSV : tailles, phase et, si
  possible, transmission en intensité ; en amplitude si le nom de la colonne contient « amp »).

La phase est arrondie à 16 niveaux par défaut (64 au maximum). À l'écran, les couleurs montrent la
phase vue de loin et les atomes vus de près. L'hologramme demande un réseau carré ou rectangulaire,
non tourné ; l'image est à l'endroit pour un observateur qui regarde la puce depuis le côté où va
la lumière. Au plus 20 millions de cellules par métasurface (5 millions pour l'export GDS, où
chaque cellule est une référence).

Limites : le couplage entre atomes voisins de tailles différentes n'est pas pris en compte.

## Mode Simuler (RCWA)

Simule la cellule unité d'une métasurface du dessin, telle qu'elle est dessinée (atomes, réseau
carré, rectangulaire, hexagonal ou oblique), par la méthode RCWA (Fourier modal method, matrices de
diffusion de Rumpf, PIER B 35, 2011). Bouton « Simuler cette cellule » à l'étape 4, ou mode Simuler.

* **Empilement** : matériau des atomes (obligatoire) et leur hauteur, matériau autour des atomes,
  substrat, milieu au-dessus, couches minces sous les atomes ; lumière venant du substrat ou du
  dessus. Matériaux intégrés avec leurs formules publiées et leur domaine de validité (SiO₂, Si₃N₄,
  TiO₂ rutile, saphir, Si au-delà de 1,36 µm, Si amorphe de 0,25 à 2,5 µm, PMMA, eau, air), indice
  constant n + ik, ou mesures importées (fichier texte : longueur d'onde en nm ou µm, n, k). Le Si
  amorphe intégré est un film typique (modèle de Tauc-Lorentz, Jellison et Modine 1996 : n ≈ 4,20 +
  0,42i à 633 nm, 3,46 à 1550 nm) ; les métaux, votre propre a-Si et le TiO₂ déposé par ALD dépendent
  du dépôt : importez vos mesures d'ellipsométrie.
* **Résultats enregistrés** : chaque simulation terminée est gardée avec le projet (30 au plus),
  retrouvée au démarrage suivant, et écrite dans le fichier .json du projet ; la liste « Simulations
  enregistrées » permet de les réafficher ou de les supprimer.
* **Source** : longueur d'onde dans le vide, angles θ et φ. Les polarisations p et s sont calculées
  ensemble ; on choisit ensuite TM (p), TE (s), circulaire σ± = (x ± iy)/√2 ou non polarisée.
* **Balayages** : longueur d'onde, angles, hauteur, pas du réseau, toute taille ou orientation d'un
  atome ; un ou deux paramètres (carte 2D), 100 000 calculs au plus (calculés par paquets, la mémoire reste bornée).
* **Résultats** : courbes (puissance en %, amplitude ou dB, et phase dans un second graphe),
  carte 2D, plan de Fourier avec tous les ordres de diffraction propagatifs, matrices de Jones de
  l'ordre 0 en base linéaire et circulaire, bilan transmission / réflexion / absorption ;
  co-polarisation, polarisation croisée, ordre 0 ou tous les ordres. Export CSV et image.
* **Table de l'étape 5** : un balayage de la taille d'un atome devient la table de phase de
  l'étape 5 en un clic (ordre 0 transmis, co-polarisé). La longueur d'onde de la fonction est
  alors celle dans le milieu de sortie.
* **Métasurface entière** : pour une lentille, un déflecteur, un vortex, un axicon ou un
  hologramme, chaque cellule différente est simulée une fois (approximation de périodicité
  locale), puis la lumière est propagée par spectre angulaire : phase en sortie, champ lointain,
  plan focal, coupe x–z, largeur du spot comparée à λ/2NA, efficacité de focalisation.
* **Précision** : 49 à 441 ordres de Fourier, troncature circulaire ; le bouton « Tester la
  convergence » refait le calcul avec 25 à 441 ordres.

Convention : exp(i(kz − ωt)), la phase augmente avec le chemin optique (même convention que
`phasefunc`). Les deux polarisations, tous les ordres et la réflexion viennent d'un seul calcul.

Vérifications faites : couche mince comparée à la formule d'Airy (T, R et phase exactes en s et p,
en incidence oblique, avec absorption) ; couches structurées comparées à grcwa (écart de 0,1 à
0,2 % sur T et R, réseaux carré et hexagonal, incidence oblique) ; R + T = 1 sans pertes ;
une lentille construite à partir d'un balayage RCWA focalise à 49,5 µm pour 50 µm demandés, avec une
largeur de spot à 1 % de λ/2NA ; un déflecteur à phase géométrique de 10° envoie la lumière à
sin θ = 0,177 (0,174 attendu).

Calcul : processeur (numpy, un calcul par cœur) ou carte graphique NVIDIA (module GPU, voir
*Installation*). Le choix est fait par l'installateur, ou demandé à la première simulation.

Sur la carte, Meta HAN travaille en mode hybride :
- **Valeurs propres** : PyTorch n'a pas d'algorithme GPU pour les problèmes propres non
  hermitiens et les confie de toute façon au processeur, une matrice après l'autre. Meta HAN les
  calcule donc en double précision sur tous les cœurs à la fois.
- **Produits et inversions de matrices** : la carte s'en charge.
- **Recouvrement** : deux paquets de points se chevauchent, pour que la carte et le processeur ne
  s'attendent pas.
- **Kz des milieux homogènes** : toujours calculés en double précision. Près d'un ordre rasant
  (anomalie de Rayleigh), la simple précision perdrait sinon tous ses chiffres.

Mesures sur une RTX 4070 Ti (12 cœurs) :

| Calcul | Processeur | Carte, simple précision |
| --- | --- | --- |
| 200 points, 121 ordres | 9,3 s | 2,1 s |
| 48 points, 441 ordres | 89 s | 17 s |
| 2000 points, 49 ordres | 13,8 s | 4,3 s |
| 400 points, 225 ordres, dans l'exe | 73 s | 17 s |

L'écart de la simple précision avec le processeur est d'environ 1e-6 en médiane, et au plus de
1e-3 près des anomalies de Rayleigh. La double précision sur la carte donne les mêmes chiffres que
le processeur, mais les cartes grand public y sont lentes : elle ne gagne que 1,3 à 2 fois.

Limites : la règle de factorisation de Laurent converge lentement pour les forts contrastes
d'indice (vérifiez avec le test de convergence) ; pas de cartes de champ dans la cellule ; un seul
niveau de méta-atomes (même hauteur, même matériau).

## Interface

    python gpfgen_app.py

Le navigateur s'ouvre sur http://127.0.0.1:8765. Tout tourne sur votre ordinateur.

* Trois sources : un réseau de méta-atomes (ellipse, deux ellipses fusionnées, croix),
  un fichier GDS avec une dose par couche, ou un GPF existant à inspecter
  (par exemple un fichier BEAMER, pour comparer les fracturations).
* Vue : couleurs par pièce, par dose ou par ordre d'écriture, champs principaux,
  grille de déflexion, barre d'échelle. Survolez une pièce pour ses dimensions.
* Lecture de l'ordre d'écriture avec le curseur du bas.
* Estimation du temps d'exposition et de la fréquence de pixel selon la dose et le courant.
* Téléchargement du GPF et de l'image.

## Ellipses fusionnées

Les ellipses qui se chevauchent sont fusionnées en un seul contour (une seule exposition),
puis coupées le long des cordes qui relient leurs points de croisement. Deux ellipses
donnent deux segments d'ellipse, une croix donne un quadrilatère et quatre calottes.
Chaque pièce garde son bord courbe entier, la découpe suit la symétrie de la forme.
Les éclats plus fins qu'un pas de faisceau sont supprimés et comptés.

```python
from gpfgen import Pattern, Settings, verify, plot

p = Pattern()
p.merged_ellipses([(0, 0, 0.16, 0.06, 0), (0.15, 0, 0.16, 0.06, 60)], dose=1.0)  # cx, cy, a, b, angle
p.ellipse(1, 0, 0.15, 0.06, angle_deg=30)
p.rect(5, 5, 20, 2)
p.add_gds("design.gds", cell="TOP", doses={(1, 0): 1.0})
p.merge_overlaps()                       # fusionne tout ce qui se chevauche, à dose égale

s = Settings(bss_nm=10, field_um=520, subfield_um=4.52, voltage_kv=100)
print(p.write_gpf("out.gpf", s))
print(verify(p, "out.gpf", s))           # relit le binaire et compare au dessin
plot("out.gpf", "out.png")
```

## Réseaux et cache

Un réseau périodique est décrit par une cellule unité et un pas. La cellule est fracturée
une seule fois ; tous les méta-atomes identiques ont donc exactement la même découpe.

```python
cell = Pattern()
cell.merged_ellipses([(0.5, 0.2, 0.30, 0.11, 25), (0.86, 0.2, 0.30, 0.11, -25)])
p = Pattern()
p.add_array(cell, origin=(0, 0), pitch=(2.002, 0.659), n=(1000, 3035))   # um
p.write_gpf("splitter.gpf", Settings(bss_nm=10))
```

Un GDS garde ses réseaux (AREF sans rotation ni miroir) ; `--flatten` les développe.
Trois façons d'écrire un réseau (`Settings.array_mode`, `--arrays`) :

* `"subfield"` (par défaut) : chaque pièce est écrite, regroupée par sous-champ, comme le
  fait BEAMER. Une déflexion principale sert à des dizaines de pièces. 27 millions de
  pièces (2 x 2 mm, deux métasurfaces) : environ 50 s, 104 Mo compressés.
* `"repeat"` : une pièce par champ avec des vecteurs de répétition. Fichier de quelques
  dizaines de ko, mais chaque pièce passe par la déflexion principale et BEAMER n'écrit
  pas ses réseaux ainsi : expérimental. Le pas doit être un multiple du LSB.
* `"explicit"` : chemin de référence lent, pour les petits réseaux (utilisé avec le PEC).

Limites : le PEC ne s'applique pas encore aux grands réseaux ; la fusion ne traite pas
les formes qui se chevauchent d'une cellule à sa voisine.

## Format, aligné sur les fichiers BEAMER du CMi

Réglages par défaut repris de fichiers écrits par BEAMER 7.3 pour l'EBPG5200 :
version `1.46 UPG`, LSB de 0,5 nm pour le champ principal et le sous-champ, champ de
520 um, sous-champ de 4,52 um, blocs d'enregistrements compressés (zlib), polygones
fermés (premier sommet répété), table des fréquences et nom du motif après l'en-tête.
Écarts connus avec BEAMER : `Resolution` vaut 1 (10 chez BEAMER, donc tailles de champ
et de motif exprimées dans une autre unité), masque `ShapeTypes` à 0xC00, et gpfgen
n'écrit que des polygones (BEAMER écrit surtout des trapèzes et des ellipses natives).
`Settings(compress=False, close_polygons=False, version="1.46UPG")` redonne l'écriture
du convertisseur Freebeam.

## Correction de proximité (PEC)

Modulation de dose longue portée avec une PSF à deux gaussiennes. Chaque pièce reçoit la
dose qui égalise l'énergie au bord des formes :

    d · f + η · B = constante,   f = erf(w/α)/2

où B est la densité du motif, pondérée par les doses, convoluée avec la gaussienne de
rétrodiffusion de portée β, et w la largeur de la pièce. Les doses sont arrondies en
classes (1 % par défaut). Par défaut la zone la plus dense garde la dose de base.

```python
s = Settings(bss_nm=2, pec_beta_um=35, pec_eta=0.6, pec_alpha_nm=7)
report = p.write_gpf("out.gpf", s)   # report["pec_dose_min"], ["pec_dose_max"], écarts d'énergie
```

    python gpfgen.py gds design.gds -o out.gpf --pec-beta 35 --pec-eta 0.6 --pec-alpha 7

Vérifié sur un réseau uniforme : les doses au centre et au coin retrouvent les valeurs
analytiques (réseau infini et quart de plan). Limites : une dose par pièce, pas de
découpe à l'intérieur d'une forme, donc pas de correction fine à courte portée ;
le modèle à deux gaussiennes est approximatif. Les préréglages de l'interface viennent
d'un cours de Georgia Tech (ajustements sur simulation, résine ZEP520A sur divers
substrats) ; à remplacer par la PSF de votre empilement et à valider par un test de dose.

## Ligne de commande

    python gpfgen.py gds design.gds -o out.gpf --cell TOP --dose 1/0=1.0 --merge --bss 2
    python gpfgen.py info out.gpf        # en-tête et statistiques, pour tout GPF
    python gpfgen.py dump out.gpf
    python gpfgen.py plot out.gpf -o out.png --window -2 -2 2 2

## Ce que fait la fracturation

* Coordonnées sur la grille du sous-champ (0,5 nm par défaut).
* Les formes plus petites que le sous-champ sont écrites entières, jamais coupées à une
  frontière de champ ou de sous-champ.
* Les grandes formes sont coupées sur la grille de déflexion.
* Champs équilibrés et centrés sur le motif. L'origine du GPF est le centre de la boîte
  englobante (`origin_um` dans le rapport).
* Dose relative par forme (> 0,5). Pas de correction d'effet de proximité.

## À vérifier avant toute exposition

Le format suit le convertisseur libre Freebeam (Yale) et les fichiers BEAMER du CMi.
Vérifié ici : le binaire relu redonne la géométrie d'entrée, et le même lecteur décode
les fichiers BEAMER. Non vérifié : l'acceptation par un vrai EBPG.

1. Chargez le fichier dans cjob : l'en-tête est accepté ou non.
2. Ouvrez `test_small.gpf` dans cview sur la console de l'EBPG.
3. Dans cview, contrôlez une frontière de champ, un coin du réseau et le pas entre piliers.
4. Première exposition : petit test de dose sur une puce d'essai, contrôle au MEB.
