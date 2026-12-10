# MetaHAN : créer le logiciel à installer

MetaHAN s'ouvre dans sa propre fenêtre, sans navigateur ni Python à installer pour
l'utilisateur. Le programme doit être construit une fois sur chaque système
(Windows sur Windows, macOS sur un Mac), de l'une des deux façons ci-dessous.

## Façon 1 : sur votre ordinateur

Il faut Python 3.10 ou plus récent (python.org), seulement pour la construction.

- **Windows** : double-cliquez `build_windows.bat`. Résultat :
  - `dist\MetaHAN_Setup.exe` (environ 40 Mo), l'installateur à distribuer. Il demande
    processeur seulement ou processeur + GPU NVIDIA, télécharge si besoin le module GPU
    (PyTorch CUDA, 2,6 Go), puis crée les raccourcis et l'entrée de désinstallation ;
  - `dist\MetaHAN.exe` (environ 28 Mo), le même logiciel sans installation : un seul fichier à
    copier où vous voulez, avec le module GPU installable depuis ses Réglages.
  Le script commence par `python make_licenses.py`, qui refait `THIRD_PARTY_LICENSES.txt`
  (licences des bibliothèques incluses, affichées dans Réglages › À propos) ; l'installateur
  copie ce fichier à côté du programme.
- **macOS** : dans le Terminal, `./build_mac.sh`. Résultat : `dist/MetaHAN.app`,
  à glisser dans Applications, et `dist/MetaHAN-mac.zip` pour le partager.

## Façon 2 : automatiquement sur GitHub (Windows, macOS et Linux d'un coup)

1. Mettez ce dossier dans un dépôt GitHub (privé si vous voulez).
2. Onglet **Actions**, puis **build**, puis **Run workflow**.
3. Après 5 à 10 minutes, les trois programmes sont dans la section *Artifacts* du run.
   Si vous poussez une étiquette (`git tag v1.0.0 && git push --tags`), ils sont aussi
   publiés dans une *Release* téléchargeable.

## Premier lancement

Le programme n'est pas signé par un certificat payant, donc le système avertit :
- **Windows** : « Windows a protégé votre ordinateur » → *Informations
  complémentaires* → *Exécuter quand même*.
- **macOS** : clic droit sur MetaHAN.app → *Ouvrir* → *Ouvrir*
  (une seule fois ; ensuite le double-clic suffit).

## Bon à savoir

- Les fichiers (GDS, GPF, .json, images) s'enregistrent avec la fenêtre « Enregistrer
  sous » habituelle du système.
- La bibliothèque de méta-atomes et de métasurfaces reste dans `~/.gpfgen/library.json`,
  partagée avec la version lancée par `python gpfgen_app.py`.
- `python metahan.py` lance la même fenêtre sans construire de programme ;
  `python metahan.py --browser` ouvre l'interface dans le navigateur.
- Windows 10 et 11 ont déjà le composant d'affichage nécessaire (WebView2).
