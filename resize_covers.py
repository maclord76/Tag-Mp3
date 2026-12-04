import os
import argparse

import requests
import time
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC, error
from PIL import Image
import io

# Headers pour éviter d'être bloqué par iTunes (403/429)
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
}

# MusicBrainz recommande un User-Agent identifiable et limite son API à une
# requête par seconde. Les appels à cette source ne sont faits qu'en dernier
# recours, après Apple Music et Discogs.
MUSICBRAINZ_HEADERS = {
    **HEADERS,
    'User-Agent': 'Tagger/1.0 (MusicBrainz cover-art lookup)',
}

def get_itunes_cover(artist, title, retries=3, delay=5):
    url = "https://itunes.apple.com/search"
    params = {"term": f"{artist} {title}", "entity": "song", "limit": 1, "country": "FR"}
    
    for attempt in range(retries):
        try:
            response = requests.get(url, params=params, headers=HEADERS, timeout=10)
            
            if response.status_code in [403, 429]:
                reason = "Interdit (403)" if response.status_code == 403 else "Trop de requêtes (429)"
                print(f"{reason}. Attente de {delay} secondes... (Tentative {attempt + 1}/{retries})")
                time.sleep(delay)
                delay *= 2 # Backoff exponentiel
                continue
                
            response.raise_for_status()
            data = response.json()
            
            if data['resultCount'] > 0:
                artwork_url = data['results'][0].get('artworkUrl100')
                if not artwork_url:
                    artwork_url = data['results'][0].get('artworkUrl600') or data['results'][0].get('artworkUrl30')
                
                if artwork_url:
                    img_response = requests.get(artwork_url, headers=HEADERS, timeout=10)
                    img_response.raise_for_status()
                    return img_response.content
            else:
                return None
                
        except requests.exceptions.RequestException as e:
            if attempt < retries - 1:
                print(f"Erreur lors de la requête : {e}. Nouvel essai dans {delay}s...")
                time.sleep(delay)
                delay *= 2
            else:
                print(f"Erreur lors de la recherche iTunes après {retries} tentatives : {e}")
    
    return None
    
def get_discogs_cover(artist, title, delay=5):
    """Recherche une pochette sur Discogs si iTunes échoue."""
    # Étape 1 : Recherche pour obtenir le resource_url.
    search_url = "https://api.discogs.com/database/search"
    params = {"q": f"{artist} - {title}", "type": "release"}
    
    try:
        response = requests.get(search_url, params=params, headers=HEADERS, timeout=10)
        if response.status_code == 429:
            time.sleep(delay * 2)
            response = requests.get(search_url, params=params, headers=HEADERS, timeout=10)
            
        response.raise_for_status()
        data = response.json()
        
        if data.get('results'):
            resource_url = data['results'][0].get('resource_url')
            if not resource_url:
                return None
                
            # Étape 2 : Récupérer les détails de la release pour avoir les URLs d'images
            # (Disponible sans jeton via le resource_url individuel)
            time.sleep(1) # Petit délai de courtoisie
            detail_response = requests.get(resource_url, headers=HEADERS, timeout=10)
            detail_response.raise_for_status()
            detail_data = detail_response.json()
            
            images = detail_data.get('images')
            if images:
                # Chercher l'image primaire, sinon la première disponible
                img_url = None
                for img in images:
                    if img.get('type') == 'primary':
                        img_url = img.get('resource_url')
                        break
                if not img_url:
                    img_url = images[0].get('resource_url')
                
                if img_url:
                    img_response = requests.get(img_url, headers=HEADERS, timeout=10)
                    img_response.raise_for_status()
                    return img_response.content
    except Exception:
        # On reste silencieux selon la demande de l'utilisateur
        pass
        
    return None


def get_musicbrainz_cover(artist, title, delay=5):
    """Recherche une pochette via MusicBrainz et le Cover Art Archive.

    MusicBrainz identifie d'abord un enregistrement, puis les sorties qui y
    sont associées. Le Cover Art Archive fournit ensuite l'image de face de la
    première sortie disposant d'une pochette.
    """
    search_url = "https://musicbrainz.org/ws/2/recording"
    # Les guillemets et antislashs font partie de la syntaxe de recherche de
    # MusicBrainz ; on les échappe pour conserver le titre tel quel.
    escaped_artist = artist.replace("\\", "\\\\").replace('"', '\\"')
    escaped_title = title.replace("\\", "\\\\").replace('"', '\\"')
    search_params = {
        "query": f'artist:"{escaped_artist}" AND recording:"{escaped_title}"',
        "fmt": "json",
        "limit": 3,
    }

    try:
        response = requests.get(
            search_url, params=search_params, headers=MUSICBRAINZ_HEADERS, timeout=10
        )
        if response.status_code == 503:
            time.sleep(max(delay, 1))
            response = requests.get(
                search_url, params=search_params, headers=MUSICBRAINZ_HEADERS, timeout=10
            )
        response.raise_for_status()

        recordings = response.json().get("recordings", [])
        for recording in recordings:
            recording_id = recording.get("id")
            if not recording_id:
                continue

            # L'API MusicBrainz impose au plus une requête par seconde.
            time.sleep(1)
            detail_url = f"https://musicbrainz.org/ws/2/recording/{recording_id}"
            detail_response = requests.get(
                detail_url,
                params={"inc": "releases", "fmt": "json"},
                headers=MUSICBRAINZ_HEADERS,
                timeout=10,
            )
            if detail_response.status_code == 503:
                time.sleep(max(delay, 1))
                continue
            detail_response.raise_for_status()

            releases = detail_response.json().get("releases", [])
            # Les éditions officielles sont en général les plus pertinentes.
            releases.sort(key=lambda release: release.get("status") != "Official")
            for release in releases:
                release_id = release.get("id")
                if not release_id:
                    continue

                time.sleep(1)
                cover_response = requests.get(
                    f"https://coverartarchive.org/release/{release_id}/front-500",
                    headers=MUSICBRAINZ_HEADERS,
                    timeout=10,
                )
                if cover_response.status_code == 404:
                    continue
                if cover_response.status_code == 503:
                    time.sleep(max(delay, 1))
                    continue
                cover_response.raise_for_status()
                return cover_response.content

            # Une édition précise peut ne pas avoir de visuel, tandis que son
            # album (release group) en possède un. C'est particulièrement
            # fréquent pour les sorties numériques et les singles.
            for release in releases:
                release_group_id = release.get("release-group", {}).get("id")
                if not release_group_id:
                    continue

                cover_response = requests.get(
                    f"https://coverartarchive.org/release-group/{release_group_id}/front-500",
                    headers=MUSICBRAINZ_HEADERS,
                    timeout=10,
                )
                if cover_response.status_code in (404, 503):
                    continue
                cover_response.raise_for_status()
                return cover_response.content
    except (requests.exceptions.RequestException, ValueError):
        # Une source de secours ne doit pas interrompre le traitement du lot.
        pass

    return None


def process_image(image_data):
    """Redimensionne l'image en 100x100 si nécessaire et assure le format RGB pour JPEG."""
    try:
        img = Image.open(io.BytesIO(image_data))
        if img.size != (100, 100) or img.mode != 'RGB' or img.format != 'JPEG':
            if img.size != (100, 100):
                print(f"Redimensionnement de l'image de {img.size} vers (100, 100)...")
                img = img.resize((100, 100), Image.LANCZOS)
            
            # Conversion en RGB nécessaire pour sauvegarder en JPEG si l'original est en mode palette (P) ou autre
            if img.mode != 'RGB':
                img = img.convert('RGB')
                
            output = io.BytesIO()
            img.save(output, format="JPEG")
            return output.getvalue()
        return image_data
    except Exception as e:
        print(f"Erreur lors du traitement de l'image : {e}")
        return image_data

def check_and_fix_existing_cover(file_path):
    """Vérifie si une pochette existe et la redimensionne si nécessaire."""
    try:
        audio = MP3(file_path, ID3=ID3)
        if not audio.tags:
            return False
            
        apics = [v for k, v in audio.tags.items() if k.startswith('APIC')]
        if not apics:
            return False
            
        # On prend la première pochette trouvée
        apic = apics[0]
        image_data = apic.data
        
        try:
            img = Image.open(io.BytesIO(image_data))
            if img.size != (100, 100):
                print(f"Redimensionnement de la pochette existante ({img.size[0]}x{img.size[1]}) pour {file_path}")
                processed_data = process_image(image_data)
                add_cover_to_mp3(file_path, processed_data)
                return True
            else:
                return True
        except Exception as e:
            print(f"Erreur lors de la lecture de l'image existante : {e}")
            return False
            
    except Exception as e:
        print(f"Erreur lors de la vérification de la pochette : {e}")
        return False

def add_cover_to_mp3(file_path, image_data):
    """Ajoute l'image au tag ID3 du fichier MP3."""
    try:
        audio = MP3(file_path, ID3=ID3)
        
        # Ajouter les tags s'ils n'existent pas
        try:
            audio.add_tags()
        except error:
            pass # Les tags existent déjà
            
        # Supprimer les anciennes pochettes pour éviter les doublons
        audio.tags.delall("APIC")
        
        audio.tags.add(
            APIC(
                encoding=3,
                mime='image/jpeg',
                type=3, # 3 = Front Cover
                desc=u'Cover',
                data=image_data
            )
        )
        audio.save()
        print(f"Pochette ajoutée avec succès à {file_path}")
        return True
    except Exception as e:
        print(f"Erreur lors de l'ajout de la pochette à {file_path} : {e}")
        return False

def process_file_cover(file_path, artist, title, delay, replace_existing=False):
    """Ajoute une pochette et renvoie (statut, sauvegardé, recherche_effectuée)."""
    if not replace_existing and check_and_fix_existing_cover(file_path):
        return "existing", False, False
    image_data = get_itunes_cover(artist, title, delay=delay)
    if not image_data:
        image_data = get_discogs_cover(artist, title, delay=delay)
    if not image_data:
        image_data = get_musicbrainz_cover(artist, title, delay=delay)
    if not image_data:
        return "not_found", False, True
    saved = add_cover_to_mp3(file_path, process_image(image_data))
    return ("added" if saved else "error"), saved, True

def parse_filename(filename):
    """Extrait l'artiste et le titre du nom de fichier."""
    # Format attendu : Nomdelartiste - Nomdumorceau - Année - {classement}.mp3
    name_without_ext = os.path.splitext(filename)[0]
    parts = name_without_ext.split(' - ')
    
    if len(parts) >= 2:
        artist = parts[0].strip()
        title = parts[1].strip()
        return artist, title
    
    return None, None

def main():
    parser = argparse.ArgumentParser(description="Recherche et redimensionne les pochettes d'albums pour les fichiers MP3.")
    parser.add_argument("directory", nargs="?", default=os.getcwd(), help="Chemin du dossier contenant les fichiers MP3 (par défaut: dossier courant)")
    parser.add_argument("-t", "--timeout", type=float, default=5.0, help="Délai de temporisation en secondes entre les requêtes (défaut: 5.0)")
    
    args = parser.parse_args()
    target_dir = os.path.abspath(args.directory)
    
    if not os.path.isdir(target_dir):
        print(f"Erreur : Le dossier '{target_dir}' n'existe pas.")
        return

    print(f"Traitement des fichiers dans : {target_dir}")
    
    files = [f for f in os.listdir(target_dir) if f.lower().endswith('.mp3')]
    
    if not files:
        print("Aucun fichier MP3 trouvé.")
        return

    missing_covers_path = os.path.join(target_dir, "manquants.txt")
    print(f"Les fichiers sans pochette seront listés dans : {missing_covers_path}")
    
    with open(missing_covers_path, "w", encoding="utf-8") as f_missing:
        for filename in files:
            file_path = os.path.join(target_dir, filename)
            
            artist, title = parse_filename(filename)
            
            if artist and title:
                status, _, searched = process_file_cover(file_path, artist, title, args.timeout)
                if status == "not_found":
                    f_missing.write(f"{filename}\n")
                    f_missing.flush()
                elif status == "error":
                    f_missing.write(f"{filename} (Erreur de pochette)\n")
                    f_missing.flush()
                if searched:
                    time.sleep(args.timeout)
            else:
                f_missing.write(f"{filename} (Erreur de nom)\n")
                f_missing.flush()



if __name__ == "__main__":
    main()
