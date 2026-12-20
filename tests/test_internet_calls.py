import unittest
import json
from unittest.mock import patch
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
import test_account as fixtures
from app.main import app
from app.auth import create_session_token
from app.models import InternetCall, InternetCallCandidate, User, Vehicle

class InternetCallTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.AccountTests(); self.case.setUp(); self.addCleanup(self.case.tearDown)
        self.case.seed_activity(); self.caller=self.case.client
        self.owner=TestClient(app); self.addCleanup(self.owner.close)
        with self.case.sessions() as db:
            self.vehicle=db.query(Vehicle).filter_by(user_id=self.case.other_id).one().id
            self.owner.cookies.set('sampark_token',create_session_token(db.get(User,self.case.other_id)))
    def start(self):
        response=self.caller.post('/api/calls',json={'vehicle_id':self.vehicle})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['id']
    def test_consent_signaling_and_end(self):
        call=self.start(); path='/api/calls/'+call
        self.assertEqual(self.caller.post(path,json={'action':'accept'}).status_code,409)
        sdp='v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n'
        self.assertEqual(self.caller.post(path,json={'action':'offer','sdp':sdp}).status_code,409)
        self.assertEqual(self.owner.post(path,json={'action':'accept'}).status_code,200)
        self.assertEqual(self.owner.post(path,json={'action':'offer','sdp':sdp}).status_code,409)
        self.assertEqual(self.caller.post(path,json={'action':'offer','sdp':sdp}).status_code,200)
        self.assertEqual(self.owner.get('/api/calls/current').json()['call']['offer'],sdp)
        self.assertIsNone(self.caller.get('/api/calls/current').json()['call']['offer'])
        self.assertEqual(self.owner.post(path,json={'action':'answer','sdp':sdp}).status_code,200)
        self.assertEqual(self.caller.get('/api/calls/current').json()['call']['answer'],sdp)
        self.caller.post(path,json={'action':'end'})
        with self.case.sessions() as db:
            row=db.get(InternetCall,call); self.assertEqual(row.state,'ended'); self.assertIsNone(row.offer);self.assertIsNone(row.answer)
    def test_access_privacy_and_busy(self):
        guest=TestClient(app);self.addCleanup(guest.close)
        self.assertEqual(guest.post('/api/calls',json={'vehicle_id':self.vehicle}).status_code,403)
        self.assertEqual(self.owner.post('/api/calls',json={'vehicle_id':self.vehicle}).status_code,400)
        call=self.start()
        self.assertEqual(self.caller.post('/api/calls',json={'vehicle_id':self.vehicle}).status_code,409)
        self.assertEqual(guest.get('/api/calls/current').status_code,403)
        text=self.owner.get('/api/calls/current').text
        self.assertNotIn('9876543210',text);self.assertNotIn('owner@example.com',text)
        self.assertIn(self.caller.post('/api/calls/'+call,data={'action':'end'}).status_code,(415,422))
        self.assertEqual(self.caller.post('/api/calls/'+call,json={'action':'end'},headers={'Origin':'https://unrelated.example'}).status_code,403)
    def test_timeout_decline_and_hidden_vehicle(self):
        call=self.start()
        with self.case.sessions() as db:
            db.get(InternetCall,call).expires_at=datetime.utcnow()-timedelta(seconds=1);db.commit()
        self.assertEqual(self.owner.get('/api/calls/current').json()['call']['state'],'ended')
        call=self.start()
        self.assertEqual(self.owner.post('/api/calls/'+call,json={'action':'decline'}).json()['state'],'declined')
        with self.case.sessions() as db:
            db.get(Vehicle,self.vehicle).is_active=False;db.commit()
        self.assertEqual(self.caller.post('/api/calls',json={'vehicle_id':self.vehicle}).status_code,404)
    def test_unrelated_user_cannot_read_or_change_signals(self):
        call=self.start();other=TestClient(app);self.addCleanup(other.close)
        with self.case.sessions() as db:
            user=User(name='Stranger',phone='9000000011',hashed_password='unused');db.add(user);db.commit()
            other.cookies.set('sampark_token',create_session_token(user))
        self.assertIsNone(other.get('/api/calls/current').json()['call'])
        self.assertEqual(other.post('/api/calls/'+call,json={'action':'end'}).status_code,404)
    def test_deleted_accounts_remove_signaling(self):
        self.start();csrf=self.case.csrf('/account')
        response=self.caller.post('/account/delete',data={'csrf':csrf,'current_password':'OriginalPass123!','confirmation':'DELETE'},follow_redirects=False)
        self.assertEqual(response.status_code,303)
        with self.case.sessions() as db:self.assertEqual(db.query(InternetCall).count(),0)

    def test_other_tabs_do_not_keep_an_accepted_call_alive(self):
        call=self.start()
        self.owner.post('/api/calls/'+call,json={'action':'accept'})
        old=datetime.utcnow()-timedelta(seconds=10)
        with self.case.sessions() as db:
            db.get(InternetCall,call).owner_seen=old;db.commit()
        self.owner.get('/api/calls/current')
        with self.case.sessions() as db:self.assertEqual(db.get(InternetCall,call).owner_seen,old)
        self.owner.get('/api/calls/current',params={'active':call})
        with self.case.sessions() as db:self.assertGreater(db.get(InternetCall,call).owner_seen,old)

    def test_trickle_routes_are_private_and_removed_on_end(self):
        call=self.start();path='/api/calls/'+call
        candidate=json.dumps({'candidate':'candidate:1 1 UDP 1 192.0.2.1 1234 typ host','sdpMid':'0','sdpMLineIndex':0})
        self.assertEqual(self.caller.post(path,json={'action':'candidate','candidate':candidate}).status_code,409)
        self.owner.post(path,json={'action':'accept'})
        self.assertEqual(self.caller.post(path,json={'action':'candidate','candidate':candidate}).status_code,200)
        received=self.owner.get('/api/calls/current',params={'active':call}).json()['call']['candidates']
        self.assertEqual(received[0]['candidate']['sdpMid'],'0')
        self.assertEqual(self.caller.get('/api/calls/current').json()['call']['candidates'],[])
        self.assertEqual(self.owner.post(path,json={'action':'candidate','candidate':'[]'}).status_code,400)
        self.caller.post(path,json={'action':'end'})
        with self.case.sessions() as db:self.assertEqual(db.query(InternetCallCandidate).count(),0)

    def test_prepared_offer_is_withheld_until_acceptance(self):
        sdp='v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n'
        response=self.caller.post('/api/calls',json={'vehicle_id':self.vehicle,'offer':sdp})
        self.assertEqual(response.status_code,200,response.text)
        call=response.json()['id'];path='/api/calls/'+call
        self.assertIsNone(response.json()['offer'])
        self.assertIsNone(self.owner.get('/api/calls/current').json()['call']['offer'])
        self.assertEqual(self.owner.post(path,json={'action':'accept'}).json()['offer'],sdp)
        self.assertEqual(self.caller.post(path,json={'action':'offer','sdp':sdp}).status_code,409)

    def test_batched_routes_validate_every_entry_and_stay_private(self):
        call=self.start();path='/api/calls/'+call
        candidate=json.dumps({'candidate':'candidate:1 1 UDP 1 192.0.2.1 1234 typ host','sdpMid':'0','sdpMLineIndex':0})
        self.assertEqual(self.caller.post(path,json={'action':'candidates','candidates':[candidate]}).status_code,409)
        self.owner.post(path,json={'action':'accept'})
        self.assertEqual(self.caller.post(path,json={'action':'candidates','candidates':[candidate,'{}']}).status_code,400)
        with self.case.sessions() as db:self.assertEqual(db.query(InternetCallCandidate).count(),0)
        self.assertEqual(self.caller.post(path,json={'action':'candidates','candidates':[candidate]*17}).status_code,422)
        self.assertEqual(self.caller.post(path,json={'action':'candidates','candidates':[candidate]*2}).status_code,200)
        self.assertEqual(len(self.owner.get('/api/calls/current').json()['call']['candidates']),2)
        self.assertEqual(self.caller.get('/api/calls/current').json()['call']['candidates'],[])
        self.assertEqual(self.owner.post(path,json={'action':'candidates','candidates':['x'*4097]}).status_code,400)

    def test_invalid_prepared_offer_and_throttled_heartbeat(self):
        self.assertEqual(self.caller.post('/api/calls',json={'vehicle_id':self.vehicle,'offer':'v=0\r\nm=video 9 RTP/AVP 96'}).status_code,400)
        call=self.start();self.owner.post('/api/calls/'+call,json={'action':'accept'})
        with self.case.sessions() as db:previous=db.get(InternetCall,call).owner_seen
        for _ in range(3):self.owner.get('/api/calls/current',params={'active':call})
        with self.case.sessions() as db:self.assertEqual(db.get(InternetCall,call).owner_seen,previous)

    def test_push_queue_failure_does_not_break_the_call(self):
        with patch('app.routes.calls.queue_notification',side_effect=RuntimeError('offline')):
            call=self.start()
        self.assertEqual(self.owner.get('/api/calls/current').json()['call']['id'],call)
