"""Fake HTTP only; never opens sockets."""
import unittest
from unittest.mock import patch
from run_onds_sip import sip_worker

class Pipe:
    def __init__(self): self.messages = []
    def send(self, value): self.messages.append(value)
    def close(self): pass

class Response:
    status = 200
    def getheader(self, name, default=None):
        return {"Content-Type":"application/json"}.get(name, default)
    def read(self, limit): return b'{"symbol":"ONDS","bars":[],"next_page_token":null}'

class Connection:
    def __init__(self, *args, **kwargs): self.sent = None
    def request(self, method, target, headers): self.sent = headers
    def getresponse(self): return Response()
    def close(self): pass

class TransportTests(unittest.TestCase):
    def test_paper_headers_only_in_memory(self):
        pipe = Pipe()
        connection = Connection()
        with patch("run_onds_sip.http.client.HTTPSConnection", return_value=connection):
            sip_worker(pipe, "/v2/stocks/ONDS/bars?feed=sip", "fake-id", "fake-secret")
        self.assertEqual(connection.sent["APCA-API-KEY-ID"], "fake-id")
        self.assertEqual(pipe.messages[0][0], "ok")
        self.assertNotIn(b"fake-secret", pipe.messages[0][1])
    def test_error_message_does_not_expose_exception(self):
        pipe = Pipe()
        with patch("run_onds_sip.http.client.HTTPSConnection",
                   side_effect=ValueError("fake-private-value")):
            sip_worker(pipe, "/v2/stocks/ONDS/bars", "fake-id", "fake-secret")
        self.assertEqual(pipe.messages, [("error", "sip_transport_rejected")])
