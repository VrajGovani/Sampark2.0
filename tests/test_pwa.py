import base64
import json
import os
import unittest
import time
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
from pywebpush import WebPushException

from app.auth import create_session_token, hash_password
from app.main import app
from app.models import PushSubscription, User
from app.push_service import deliver_notifications, queue_notification
import test_account as account_fixtures


class PWATests(unittest.TestCase):
    def setUp(self):
        self.case = account_fixtures.AccountTests()
        self.case.setUp()
        self.client = self.case.client
        self.addCleanup(self.case.tearDown)
        key = ec.generate_private_key(ec.SECP256R1())
        encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b'=').decode()
        self.public = encode(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        private = encode(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.env = patch.dict(os.environ, {'VAPID_PUBLIC_KEY':self.public, 'VAPID_PRIVATE_KEY':private, 'VAPID_SUBJECT':'mailto:test@example.com'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.push = patch('app.push_service.webpush')
        self.sender = self.push.start()
        self.addCleanup(self.push.stop)

    def subscription(self, endpoint='https://fcm.googleapis.com/fcm/send/test-device'):
        response = self.client.get('/api/push/config')
        self.assertEqual(response.status_code, 200)
        return {'endpoint':endpoint, 'keys':{'p256dh':self.public, 'auth':base64.urlsafe_b64encode(b'0123456789abcdef').rstrip(b'=').decode()}, 'csrf':response.json()['csrf']}

    def test_install_assets_and_manifest(self):
        response = self.client.get('/manifest.webmanifest')
        self.assertEqual(response.status_code, 200)
        manifest = response.json()
        self.assertEqual(manifest['name'], 'Connectra')
        self.assertEqual(manifest['display'], 'standalone')
        self.assertEqual({item['sizes'] for item in manifest['icons']}, {'192x192','512x512'})
        for icon in manifest['icons']:
            image = self.client.get(icon['src'])
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.headers['content-type'], 'image/png')
        worker = self.client.get('/service-worker.js')
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker.headers['cache-control'], 'no-cache')
        self.assertIn('Never cache private HTML', worker.text)
        self.assertEqual(self.client.get('/static/pwa/offline.html').status_code, 200)

    def test_push_requires_sign_in_and_csrf_and_hides_private_key(self):
        anonymous = TestClient(app)
        self.assertEqual(anonymous.get('/api/push/config').status_code, 403)
        anonymous.close()
        response = self.client.get('/api/push/config')
        self.assertTrue(response.json()['configured'])
        self.assertNotIn('private', response.text)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        payload = self.subscription()
        payload['csrf'] = 'wrong'
        self.assertEqual(self.client.post('/api/push/subscribe', json=payload).status_code, 403)

    def test_subscribe_is_idempotent_and_unsubscribe_is_scoped(self):
        payload = self.subscription()
        for _ in range(2):
            self.assertEqual(self.client.post('/api/push/subscribe', json=payload).status_code, 200)
        with self.case.sessions() as db:
            self.assertEqual(db.query(PushSubscription).count(), 1)
            other_token = create_session_token(db.get(User, self.case.other_id))
        other = TestClient(app)
        other.cookies.set('sampark_token', other_token)
        csrf = other.get('/api/push/config').json()['csrf']
        other.post('/api/push/unsubscribe', json={'endpoint':payload['endpoint'], 'csrf':csrf})
        other.close()
        with self.case.sessions() as db:
            self.assertEqual(db.query(PushSubscription).count(), 1)
        self.assertEqual(self.client.post('/api/push/unsubscribe', json={'endpoint':payload['endpoint'], 'csrf':payload['csrf']}).status_code, 200)
        with self.case.sessions() as db:
            self.assertEqual(db.query(PushSubscription).count(), 0)

    def test_untrusted_push_endpoints_and_keys_rejected(self):
        for endpoint in ('https://127.0.0.1/private', 'http://fcm.googleapis.com/test', 'https://fcm.googleapis.com.attacker.invalid/test', 'https://fcm.googleapis.com:999/test', 'https://[broken'):
            payload = self.subscription(endpoint)
            self.assertEqual(self.client.post('/api/push/subscribe', json=payload).status_code, 400)
        payload = self.subscription()
        payload['keys']['p256dh'] = 'bad'
        self.assertEqual(self.client.post('/api/push/subscribe', json=payload).status_code, 400)

    def test_notifications_do_not_contain_private_messages_and_old_credentials_stop_push(self):
        payload = self.subscription()
        self.client.post('/api/push/subscribe', json=payload)
        with self.case.sessions() as db:
            user = db.get(User, self.case.user_id)
            tasks = BackgroundTasks()
            queue_notification(tasks, db, user, 'message')
            self.assertEqual(len(tasks.tasks), 1)
            task = tasks.tasks[0]
            task.func(*task.args, **task.kwargs)
            data = json.loads(self.sender.call_args.kwargs['data'])
            self.assertEqual(data['url'], '/messages')
            self.assertNotIn(user.phone, str(data))
            self.assertNotIn(user.email, str(data))
            user.hashed_password = hash_password('ChangedPassword123!')
            tasks = BackgroundTasks()
            queue_notification(tasks, db, user, 'message')
            self.assertEqual(len(tasks.tasks), 0)

    def test_logout_cleans_current_device_subscription(self):
        payload = self.subscription()
        self.client.post('/api/push/subscribe', json=payload)
        self.assertEqual(self.client.get('/logout', follow_redirects=False).status_code, 303)
        with self.case.sessions() as db:
            self.assertEqual(db.query(PushSubscription).count(), 0)

    def test_chat_and_vehicle_alert_send_push_only_to_opted_in_owner(self):
        from app.models import Vehicle
        self.case.seed_activity()
        self.client.post('/api/push/subscribe', json=self.subscription())
        with self.case.sessions() as db:
            vehicle = db.query(Vehicle).filter(Vehicle.user_id == self.case.user_id).one()
            vehicle_id, plate = vehicle.id, vehicle.vehicle_number
            token = create_session_token(db.get(User, self.case.other_id))
        other = TestClient(app)
        other.cookies.set('sampark_token', token)
        response = other.post(f'/messages/{vehicle_id}/{self.case.other_id}', json={'message':'Private message body'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.sender.call_count, 1)
        self.assertNotIn('Private message body', self.sender.call_args.kwargs['data'])
        with patch('app.routes.search.send_owner_message_email', return_value='submitted'), patch('app.routes.search.send_vehicle_alert_whatsapp'):
            response = other.post('/api/alert/send', data={'vehicle_number':plate,'reason':'Parking issue'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(json.loads(self.sender.call_args.kwargs['data'])['url'], '/dashboard')
        other.close()

    def test_dead_subscriptions_pruned_without_failing_delivery(self):
        payload = self.subscription()
        self.client.post('/api/push/subscribe', json=payload)
        with self.case.sessions() as db:
            row = db.query(PushSubscription).one()
            subscription = {'hash':row.endpoint_hash, 'user_id':row.user_id, 'endpoint':row.endpoint, 'keys':payload['keys']}
        response = Mock(status_code=410)
        self.sender.side_effect = WebPushException('expired', response=response)
        with patch('app.push_service.SessionLocal', self.case.sessions):
            deliver_notifications([subscription], 'alert')
        with self.case.sessions() as db:
            self.assertEqual(db.query(PushSubscription).count(), 0)

    def test_incoming_call_uses_private_urgent_short_lived_push(self):
        from app.models import Vehicle
        self.case.seed_activity()
        self.client.post('/api/push/subscribe', json=self.subscription())
        with self.case.sessions() as db:
            vehicle_id=db.query(Vehicle).filter_by(user_id=self.case.user_id).one().id
            other_token=create_session_token(db.get(User,self.case.other_id))
        caller=TestClient(app);self.addCleanup(caller.close)
        caller.cookies.set('sampark_token',other_token)
        response=caller.post('/api/calls',json={'vehicle_id':vehicle_id})
        self.assertEqual(response.status_code,200,response.text)
        self.sender.assert_called_once()
        sent=self.sender.call_args.kwargs;payload=json.loads(sent['data'])
        self.assertEqual(payload['kind'],'call')
        self.assertEqual(payload['call_id'],response.json()['id'])
        self.assertEqual(payload['url'],'/dashboard?call='+response.json()['id'])
        self.assertEqual(sent['headers']['Urgency'],'high')
        self.assertGreater(sent['ttl'],0);self.assertLessEqual(sent['ttl'],45)
        for private in ('9876543210','owner@example.com','9123456780','other@example.com','DL01AB1234','MH12AB1234'):
            self.assertNotIn(private,sent['data'])

    def test_expired_call_push_is_not_delivered(self):
        subscription={'endpoint':'https://fcm.googleapis.com/test','keys':{}}
        deliver_notifications([subscription],'call',call={'id':'a'*32,'expires_at':int(time.time()*1000)-1000})
        self.sender.assert_not_called()

    def test_real_push_encryption_and_signing_with_mocked_transport(self):
        from pywebpush import webpush
        payload = self.subscription()
        transport = Mock()
        transport.post.return_value.status_code = 201
        result = webpush(subscription_info={'endpoint':payload['endpoint'], 'keys':payload['keys']},
                         data='test notification', vapid_private_key=os.environ['VAPID_PRIVATE_KEY'],
                         vapid_claims={'sub':'mailto:test@example.com'}, requests_session=transport, timeout=3)
        self.assertEqual(result.status_code, 201)
        transport.post.assert_called_once()


if __name__ == '__main__':
    unittest.main()
