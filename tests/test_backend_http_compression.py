import gzip
import unittest
import httpx
from backend.engine.http_client import SafeHttpClient, ExternalTransportError


class RawBytes(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data


class HttpCompressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_streamed_gzip_is_not_decoded_twice(self):
        data = b'{"data":[]}'
        compressed = gzip.compress(data)
        def handler(request):
            return httpx.Response(200, headers={"content-encoding": "gzip", "content-length": str(len(compressed)), "content-type": "application/json"}, stream=RawBytes(compressed))
        client = SafeHttpClient(transport=httpx.MockTransport(handler), resolver=lambda *_: ["93.184.216.34"])
        try:
            response = await client.request("POST", "https://images.example.test/v1/images/generations")
            self.assertEqual(response.json(), {"data": []})
            self.assertNotIn("content-encoding", response.headers)
            self.assertEqual(int(response.headers["content-length"]), len(data))
        finally:
            await client.aclose()

    async def test_decoded_size_limit_is_enforced(self):
        compressed = gzip.compress(b'x' * 10000)
        def handler(request):
            return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=RawBytes(compressed))
        client = SafeHttpClient(transport=httpx.MockTransport(handler), resolver=lambda *_: ["93.184.216.34"])
        try:
            with self.assertRaises(ExternalTransportError) as caught:
                await client.request("POST", "https://images.example.test/generate", max_response_bytes=100)
            self.assertEqual(caught.exception.code, "HTTP_RESPONSE_TOO_LARGE")
        finally:
            await client.aclose()
