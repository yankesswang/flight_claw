"""Watch scope, comparable evidence and notifications must agree on one quote.

Regression coverage for fake confidence from repeated refreshes, stale 'deals',
foreign-currency comparisons, and digest entries marked sent without being shown.
"""
import importlib.util
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'flightclaw'))
sys.path.insert(0, str(Path(__file__).parent))
from _dbfixture import TempDatabase, add_price, make_flight
import airports
import database
import watches
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes_watches import router

NOW = datetime(2026, 11, 16, 8, tzinfo=timezone.utc)


class FlightWatchTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase(); self.db.start(); airports.refresh()
        app = FastAPI(); app.include_router(router); self.client = TestClient(app)

    def tearDown(self):
        airports.refresh(); self.db.stop()

    def watch(self, **values):
        return watches.save_watch(watches.WatchSpec(name='下一站', **values))

    def fare(self, fid='scan-OW', destination='NRT', date='2027-01-15', prices=None,
             return_date=None, age_hours=0):
        prices = prices or [10000, 10000, 10000, 10000, 7000]
        with database.get_session() as s:
            s.add(make_flight(fid, destination=destination, date=date, return_date=return_date)); s.flush()
            for i, p in enumerate(prices):
                add_price(s, fid, p, NOW - timedelta(days=len(prices)-1-i, hours=age_hours))
            s.commit()

    def test_crud_validates_scopes_and_survives_reload(self):
        self.assertEqual(self.client.post('/api/watches', json={'name':'x','mode':'targeted'}).status_code,422)
        for body in [{'start':'2027-02-02'}, {'origin':'XXX'}, {'start':'2027-02-02','end':'2027-01-01'}, {'min_samples':1}, {'name':'  '}, {'budget_twd':-1}]:
            self.assertEqual(self.client.post('/api/watches',json={'name':'x',**body}).status_code,422)
        r = self.client.post('/api/watches',json={'name':'日本','mode':'targeted','destinations':['nrt']})
        self.assertEqual(r.status_code,201); w=r.json(); self.assertEqual(w['destinations'],['NRT'])
        body={k:v for k,v in w.items() if k!='id'}; body['name']='新名稱'
        self.assertEqual(self.client.put('/api/watches/'+w['id'],json=body).status_code,200)
        self.assertEqual(watches.list_watches()[0]['name'],'新名稱')
        self.assertEqual(self.client.delete('/api/watches/'+w['id']).status_code,204)
        self.assertEqual(self.client.delete('/api/watches/'+w['id']).status_code,404)

    def test_discovery_uses_scan_rows_and_shows_auditable_numbers(self):
        self.watch(); self.fare()
        g = watches.dashboard(NOW)['watches'][0]; c=g['cards'][0]
        self.assertEqual(g['special_count'],1)
        self.assertEqual((c['baseline_twd'],c['saving_twd'],c['discount_pct'],c['sample_days'],c['percentile']), (10000,3000,30,4,0))
        self.assertEqual(g['monthly'][0]['month'],'2027-01')
        self.assertFalse(watches.pending_alerts(NOW))  # opt-in only

    def test_destination_date_and_trip_type_are_independent_constraints(self):
        self.watch(mode='targeted',destinations=['NRT'],start='2027-01-01',end='2027-01-20',trip_type='roundtrip')
        self.fare('yes',return_date='2027-01-19'); self.fare('oneway')
        self.fare('return-outside',return_date='2027-01-21'); self.fare('other',destination='KIX')
        self.fare('date-outside',date='2027-02-01')
        self.assertEqual([c['flight_id'] for c in watches.dashboard(NOW)['watches'][0]['cards']],['yes'])

    def test_same_day_refreshes_do_not_manufacture_confidence(self):
        self.watch(); self.fare(prices=[10000])
        with database.get_session() as s:
            for i in range(20): add_price(s,'scan-OW',7000,NOW-timedelta(minutes=i))
            s.commit()
        c=watches.dashboard(NOW)['watches'][0]['cards'][0]
        self.assertEqual(c['sample_days'],0); self.assertFalse(c['special_low'])

    def test_expired_and_under_sampled_quotes_are_never_pushed(self):
        self.watch(notifications=True)
        self.fare('stale',age_hours=27); self.fare('thin',prices=[10000,7000])
        self.assertEqual(watches.pending_alerts(NOW),[])
        self.assertEqual(watches.dashboard(NOW)['watches'][0]['special_count'],0)

    def test_budget_filters_alerts_and_preferences_rank_destinations(self):
        self.watch(notifications=True,budget_twd=8000,preferred_destinations=['KIX'],max_per_day=1)
        self.fare('tokyo'); self.fare('osaka',destination='KIX'); self.fare('costly',prices=[20000]*4+[12000])
        alerts=watches.pending_alerts(NOW)
        self.assertEqual(len(alerts),1); self.assertIn('KIX',alerts[0]['route'])
        c=next(c for c in watches.dashboard(NOW)['watches'][0]['cards'] if c['flight_id']=='costly')
        self.assertFalse(c['notify_eligible'])

    def test_frozen_fx_is_compared_and_unknown_legacy_fx_is_omitted(self):
        self.watch(); self.fare(prices=[10000]*4)
        with database.get_session() as s:
            add_price(s,'scan-OW',200,NOW,currency='USD',price_twd=6000)
            s.commit()
        c=watches.dashboard(NOW)['watches'][0]['cards'][0]
        self.assertEqual(c['price_twd'],6000); self.assertEqual(c['discount_pct'],40)
        with database.get_session() as s:
            s.query(database.PriceHistory).filter(database.PriceHistory.currency=='USD').update({'price_twd':None}); s.commit()
        self.assertNotEqual(watches.dashboard(NOW)['watches'][0]['cards'][0]['price_twd'],200)

    def test_successful_delivery_dedup_and_taipei_daily_cap(self):
        w=self.watch(notifications=True,max_per_day=1); self.fare()
        a=watches.pending_alerts(NOW)[0]
        with database.get_session() as s:
            s.add(database.AlertLog(flight_id=a['flight_id'],kind='watch',price=7000,delivered=0,sent_at=NOW)); s.commit()
        self.assertEqual(len(watches.pending_alerts(NOW)),1)  # failures retry
        with database.get_session() as s:
            s.add(database.AlertLog(flight_id=a['flight_id'],kind='watch',price=7000,delivered=1,sent_at=NOW)); s.commit()
        self.assertEqual(watches.pending_alerts(NOW),[])
        self.assertEqual(watches.pending_alerts(NOW+timedelta(days=1)),[])  # same news
        with database.get_session() as s:
            add_price(s,'scan-OW',6000,NOW+timedelta(days=1)); s.commit()
        self.assertEqual(len(watches.pending_alerts(NOW+timedelta(days=1))),1)

    def test_monthly_minima_do_not_mix_oneway_and_roundtrip_totals(self):
        self.watch(); self.fare('oneway'); self.fare('rt',return_date='2027-01-20',prices=[20000]*4+[14000])
        monthly=watches.dashboard(NOW)['watches'][0]['monthly']
        self.assertEqual(len(monthly),2)
        self.assertEqual({m['price_twd'] for m in monthly},{7000,14000})

    def test_invalid_latest_quote_does_not_hide_valid_quote_on_same_day(self):
        self.watch(); self.fare()
        with database.get_session() as s:
            add_price(s,'scan-OW',5000,NOW+timedelta(minutes=1),price_twd=-1)
            s.commit()
        card=watches.dashboard(NOW+timedelta(minutes=2))['watches'][0]['cards'][0]
        self.assertEqual(card['price_twd'],7000)
        self.assertTrue(card['special_low'])

    def test_digest_records_only_visible_items_and_escapes_user_text(self):
        spec=importlib.util.spec_from_file_location('watch_daily_check',ROOT/'scripts/daily_check.py')
        daily=importlib.util.module_from_spec(spec); spec.loader.exec_module(daily)
        items=[{'flight_id':f'watch:{i}', 'kind':'watch', 'tier':2,'tag':'低價', 'route':'TPE → NRT',
                'dates':'2027-01-15','price':7000,'currency':'TWD','url':'https://example.com','reason':'<自訂 & 名稱>'} for i in range(7)]
        with patch.object(daily.notify,'send',return_value=(True,None)) as send, patch.object(daily.notify,'record') as record, patch.object(daily,'_trip_signal_lines',return_value=([],[])):
            daily._send_digest(items)
        self.assertEqual(record.call_count,5)
        self.assertTrue(all(c.kwargs['kind']=='watch' for c in record.call_args_list))
        self.assertIn('&lt;自訂 &amp; 名稱&gt;',send.call_args.args[0])

    def test_discovery_is_evaluated_even_with_no_manual_flights(self):
        spec=importlib.util.spec_from_file_location('watch_daily_empty',ROOT/'scripts/daily_check.py')
        daily=importlib.util.module_from_spec(spec); spec.loader.exec_module(daily)
        self.watch(notifications=True); self.fare()  # only an -OW scan row
        with patch.object(daily.watches,'pending_alerts',return_value=[{'watch':'pending'}]) as pending, patch.object(daily,'_send_digest') as send, patch.object(daily.stay_check,'pending_alerts',return_value=[]):
            daily.run()
        pending.assert_called_once(); send.assert_called_once_with([{'watch':'pending'}],[])


class CountryWatchTests(unittest.TestCase):
    setUp = FlightWatchTests.setUp
    tearDown = FlightWatchTests.tearDown
    watch = FlightWatchTests.watch
    fare = FlightWatchTests.fare

    def test_four_country_watch_excludes_other_countries_and_matches_every_airport(self):
        self.watch(mode='targeted', countries=['日本','韓國','越南','泰國'])
        for fid,dest in [('japan','NRT'),('korea','ICN'),('vietnam','DAD'),('thailand','BKK'),('other','SIN')]:
            self.fare(fid,destination=dest)
        group=watches.dashboard(NOW)['watches'][0]
        self.assertEqual(group['count'],4)
        self.assertEqual({c['country'] for c in group['cards']},{'日本','韓國','越南','泰國'})
        self.assertEqual([g['country'] for g in group['country_summary']],['日本','韓國','越南','泰國'])
        self.assertEqual(next(c['destination_label'] for c in group['cards'] if c['destination']=='DAD'),'峴港')

    def test_country_validation_and_airport_intersection(self):
        self.assertEqual(self.client.post('/api/watches',json={'name':'國家','countries':['不存在']}).status_code,422)
        self.assertEqual(self.client.post('/api/watches',json={'name':'國家','countries':['日本'],'destinations':['BKK']}).status_code,422)
        response=self.client.post('/api/watches',json={'name':'國家','countries':[' 日本 ','日本'],'mode':'targeted'})
        self.assertEqual(response.status_code,201)
        self.assertEqual(response.json()['countries'],['日本'])

    def test_country_and_trip_type_filters_do_not_hide_country_summaries(self):
        self.watch(countries=['日本','韓國','越南','泰國'])
        self.fare('jp',destination='NRT');self.fare('kr',destination='ICN')
        self.fare('kr-rt',destination='ICN',return_date='2027-01-20')
        group=watches.dashboard(NOW,country='韓國',trip_type='oneway')['watches'][0]
        self.assertEqual(group['count'],3)
        self.assertEqual(group['filtered_count'],1)
        self.assertEqual([c['flight_id'] for c in group['cards']],['kr'])
        self.assertEqual(len(group['country_summary']),4)
        self.assertEqual(next(s['count'] for s in group['country_summary'] if s['country']=='日本'),1)
        self.assertIsNone(next(s['best'] for s in group['country_summary'] if s['country']=='越南'))

    def test_distribution_uses_previous_observation_days_and_history_includes_current(self):
        self.watch(countries=['日本']);self.fare(prices=[10000,12000,14000,16000,7000])
        card=watches.dashboard(NOW)['watches'][0]['cards'][0]
        self.assertEqual(card['distribution'],{'min':10000,'p25':11500,'median':13000,'p75':14500,'max':16000})
        self.assertEqual(len(card['history']),5)
        self.assertEqual(card['history'][-1]['price_twd'],7000)

    def test_country_filter_is_applied_before_top_100_limit(self):
        self.watch(countries=['日本','泰國'])
        for n in range(101):self.fare(f'jp-{n}')
        self.fare('th',destination='BKK')
        group=watches.dashboard(NOW,country='泰國')['watches'][0]
        self.assertEqual(group['count'],102)
        self.assertEqual([c['flight_id'] for c in group['cards']],['th'])

    def test_country_shows_first_quote_without_waiting_for_history(self):
        self.watch(countries=['韓國'], notifications=True)
        self.fare('first', destination='ICN', prices=[4500])
        group = watches.dashboard(NOW)['watches'][0]
        summary = group['country_summary'][0]
        self.assertEqual(summary['best']['price_twd'], 4500)
        self.assertFalse(summary['comparable'])
        self.assertFalse(summary['best']['special_low'])
        self.assertEqual(watches.pending_alerts(NOW), [])

    def test_country_keeps_last_quote_visible_when_stale(self):
        self.watch(countries=['韓國'])
        self.fare('old', destination='ICN', prices=[4500], age_hours=27)
        summary = watches.dashboard(NOW)['watches'][0]['country_summary'][0]
        self.assertEqual(summary['best']['price_twd'], 4500)
        self.assertTrue(summary['best']['stale'])
        self.assertFalse(summary['comparable'])

    def test_old_specs_remain_unrestricted_and_options_are_available(self):
        import json
        w=self.watch()
        with database.get_session() as s:
            row=s.get(database.FlightWatch,w['id']); spec=json.loads(row.spec_json);spec.pop('countries');row.spec_json=json.dumps(spec);s.commit()
        self.assertEqual(watches.list_watches()[0]['countries'],[])
        response=self.client.get('/api/watches/options')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['suggested_countries'],['日本','韓國','越南','泰國'])


if __name__ == '__main__': unittest.main()
