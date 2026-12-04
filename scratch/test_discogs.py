import requests

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
}

def test_discogs_master(master_url):
    response = requests.get(master_url, headers=HEADERS)
    print(f"Status Code: {response.status_code}")
    if response.status_code == 200:
        print(response.text[:2000])
    else:
        print(f"Error: {response.status_code}")

if __name__ == "__main__":
    test_discogs_master("https://api.discogs.com/masters/1080695")
