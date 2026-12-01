import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aura import auth
from aura.usb_keys import discover_keys, issue_key, login_with_key, revoke_key


class USBKeysTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.patch=patch('aura.auth.users_path',return_value=self.root/'users.json')
        self.patch.start()
        auth.register_user('alice','secret-a')
        auth.register_user('bob','secret-b')
        self.drive=self.root/'flash';self.drive.mkdir()

    def tearDown(self):
        self.patch.stop();self.temp.cleanup()

    def test_multiple_accounts_and_document_key(self):
        path=issue_key('alice','secret-a',self.drive,'A')
        issue_key('bob','secret-b',self.drive,'B')
        self.assertEqual(len(discover_keys([self.drive])),2)
        user,key=login_with_key(path)
        expected_user,expected_key=auth.login('alice','secret-a')
        self.assertEqual(key,expected_key)
        encrypted=auth.encrypt_document('private document','alice',expected_key)
        self.assertEqual(auth.decrypt_document(encrypted,user['username'],key),'private document')
        self.assertEqual(user['id'],expected_user['id'])
        self.assertNotIn('secret-a',path.read_text())
        self.assertNotIn(base64.b64encode(key).decode(),path.read_text())

    def test_revocation_invalidates_copies(self):
        path=issue_key('bob','secret-b',self.drive)
        key_id=json.loads(path.read_text())['keyId']
        copy=self.drive/'copy.json';copy.write_bytes(path.read_bytes())
        revoke_key('bob','secret-b',key_id)
        for candidate in (path,copy):
            with self.assertRaises(ValueError):login_with_key(candidate)
        self.assertEqual(discover_keys([self.drive]),[])

    def test_password_change_invalidates_old_keys(self):
        path=issue_key('bob','secret-b',self.drive)
        auth.change_password('bob','secret-b','new-secret')
        with self.assertRaises(ValueError):login_with_key(path)

    def test_tampered_identity_secret_and_role_not_trusted(self):
        path=issue_key('bob','secret-b',self.drive)
        original=path.read_text()
        payload=json.loads(original)
        payload['role']='admin'
        path.write_text(json.dumps(payload))
        self.assertEqual(login_with_key(path)[0]['role'],'user')
        payload['userId']=auth.find_user('alice')['id']
        path.write_text(json.dumps(payload))
        with self.assertRaises(ValueError):login_with_key(path)
        payload=json.loads(original);payload['secret']=base64.b64encode(b'x'*32).decode()
        path.write_text(json.dumps(payload))
        with self.assertRaises(ValueError):login_with_key(path)

    def test_removed_or_malformed_media_is_not_accepted(self):
        path=issue_key('alice','secret-a',self.drive)
        path.write_text('{broken')
        self.assertEqual(discover_keys([self.drive]),[])
        path.unlink()
        with self.assertRaises(ValueError):login_with_key(path)

    def test_wrong_password_cannot_issue_or_revoke(self):
        with self.assertRaises(ValueError):issue_key('alice','wrong',self.drive)
        self.assertEqual(list(self.drive.iterdir()),[])
        with self.assertRaises(ValueError):revoke_key('alice','wrong','any-id')


if __name__=='__main__':unittest.main()
