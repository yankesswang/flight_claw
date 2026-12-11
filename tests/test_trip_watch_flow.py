"""The journey-first flow persists track links without marking anything booked."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'flightclaw'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi import FastAPI
from fastapi.testclient import TestClient
from _dbfixture import TempDatabase, make_flight
from database import get_session
from routes_trip import router
from stays import store


class JourneyWatchFlow(unittest.TestCase):
    def test_create_then_attach_tracks_preserves_the_same_unbooked_journey(self):
        db = TempDatabase('journey-watch-flow-')
        db.start()
        try:
            app = FastAPI()
            app.include_router(router)
            client = TestClient(app)
            response = client.post('/api/trips', json={
                'origin': 'KHH', 'destination': 'KIX',
                'depart_date': '2027-03-01', 'return_date': '2027-03-05',
                'adults': 3, 'rooms': 2,
            })
            self.assertEqual(response.status_code, 201)
            trip = response.json()
            self.assertEqual(trip['status'], 'planning')
            self.assertIsNone(trip['flight_id'])
            self.assertIsNone(trip['stay_track_id'])
            with get_session() as session:
                session.add(make_flight('route-test', origin='KHH', destination='KIX',
                                        date='2027-03-01', return_date='2027-03-05'))
                session.commit()
            stay = store.create_track('band', 'OSA', '2027-03-01', '2027-03-05', 3, rooms=2)
            for body in ({'flight_id': 'route-test'}, {'stay_track_id': stay['id']}):
                response = client.patch(f"/api/trips/{trip['id']}", json=body)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['id'], trip['id'])
                self.assertEqual(response.json()['status'], 'planning')
            result = client.get(f"/api/trips/{trip['id']}")
            self.assertEqual(result.status_code, 200)
            data = result.json()
            self.assertEqual(data['trip']['flight_id'], 'route-test')
            self.assertEqual(data['trip']['stay_track_id'], stay['id'])
            self.assertIsNone(data['trip']['booked_at'])
            self.assertEqual(len(client.get('/api/trips?include_past=true').json()['trips']), 1)
        finally:
            db.stop()


if __name__ == '__main__':
    unittest.main()
