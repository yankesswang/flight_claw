import os
import requests

AMADEUS_API_KEY = os.environ.get("AMADEUS_API_KEY", "")
AMADEUS_API_SECRET = os.environ.get("AMADEUS_API_SECRET", "")

BASE_URL = "https://test.api.amadeus.com"


def get_access_token():
    resp = requests.post(
        f"{BASE_URL}/v1/security/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": AMADEUS_API_KEY,
            "client_secret": AMADEUS_API_SECRET,
        },
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def search_flights(token, origin, destination, departure_date, return_date, adults=1, currency="USD", max_results=5):
    headers = {"Authorization": f"Bearer {token}"}
    params = {
        "originLocationCode": origin,
        "destinationLocationCode": destination,
        "departureDate": departure_date,
        "returnDate": return_date,
        "adults": adults,
        "currencyCode": currency,
        "max": max_results,
    }
    resp = requests.get(
        f"{BASE_URL}/v2/shopping/flight-offers",
        headers=headers,
        params=params,
    )
    resp.raise_for_status()
    return resp.json()


def print_offers(data):
    offers = data.get("data", [])
    if not offers:
        print("No flight offers found.")
        return

    print(f"Found {len(offers)} offer(s):\n")
    for i, offer in enumerate(offers, 1):
        price = offer["price"]
        itineraries = offer["itineraries"]

        print(f"--- Offer {i} ---")
        print(f"  Total price: {price['grandTotal']} {price['currency']}")

        for j, itin in enumerate(itineraries):
            label = "Outbound" if j == 0 else "Return"
            duration = itin["duration"]
            segments = itin["segments"]
            first_seg = segments[0]
            last_seg = segments[-1]
            stops = len(segments) - 1

            dep = first_seg["departure"]
            arr = last_seg["arrival"]
            carrier = first_seg["carrierCode"]

            print(f"  {label}: {dep['iataCode']} {dep['at']} -> {arr['iataCode']} {arr['at']}")
            print(f"    Duration: {duration} | Stops: {stops} | Carrier: {carrier}")
        print()


if __name__ == "__main__":
    if not AMADEUS_API_KEY or not AMADEUS_API_SECRET:
        print("Set AMADEUS_API_KEY and AMADEUS_API_SECRET environment variables.")
        exit(1)

    token = get_access_token()

    data = search_flights(
        token,
        origin="TPE",
        destination="TYO",
        departure_date="2026-08-07",
        return_date="2026-08-15",
        adults=1,
        currency="USD",
        max_results=5,
    )

    print_offers(data)
