"""Offline tests: the Microsoft provider is mocked, never contacted."""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

# This stub intentionally prevents provider network access in the test suite.
sys.modules["edge_tts"] = SimpleNamespace(Communicate=None)
import main


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        main.admission = main.Admission()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_audio_and_no_store(self):
        class Provider:
            def __init__(self, text, voice, **kwargs):
                assert text == "Olá, teste"
                assert voice == "pt-BR-FranciscaNeural"

            async def stream(self):
                yield {"type": "audio", "data": b"mp3-ficticio"}

        with patch.object(main.edge_tts, "Communicate", Provider):
            r = await self.client.post("/api/tts", json={"text": "Olá, teste"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(r.content, b"mp3-ficticio")
        self.assertEqual(main.admission.active, 0)

    async def test_limits_and_generic_errors(self):
        with patch.object(main.edge_tts, "Communicate") as provider:
            r = await self.client.post("/api/tts", content=b"x" * (main.MAX_BODY + 1))
            self.assertEqual(r.status_code, 413)

            async def chunks():
                yield b"x" * main.MAX_BODY
                yield b"x"
            r = await self.client.post("/api/tts", content=chunks())
            self.assertEqual(r.status_code, 413)
            r = await self.client.post("/api/tts", json={"text":"dado-ficticio", "rate":999})
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("dado-ficticio", r.text)
            self.assertEqual((await self.client.post("/api/tts",json={"text":"x","voice":"en-US-TestNeural"})).status_code,400)
            provider.assert_not_called()

    async def test_timeout_and_audio_limit(self):
        async def slow(*args):
            await asyncio.sleep(1)

        with patch.object(main, "SYNTHESIS_TIMEOUT", 0.01),patch.object(main, "render_audio", slow):
            r = await self.client.post("/api/tts",json={"text":"x"})
            self.assertEqual(r.status_code,504)
            self.assertEqual(main.admission.active,0)

        class Large:
            def __init__(self,*args,**kwargs): pass
            async def stream(self):
                yield {"type":"audio","data":b"x" * (main.MAX_AUDIO+1)}
        with patch.object(main.edge_tts,"Communicate",Large):
            self.assertEqual((await self.client.post("/api/tts",json={"text":"x"})).status_code,502)
            self.assertEqual(main.admission.active,0)

    async def test_rate_limit_and_cors(self):
        for _ in range(main.CLIENT_LIMIT):
            self.assertTrue(main.admission.admit("127.0.0.1"))
            main.admission.release()
        r=await self.client.post("/api/tts",json={"text":"x"})
        self.assertEqual(r.status_code,429)
        self.assertEqual(r.headers["cache-control"],"no-store")
        allowed=main.DEFAULT_ORIGINS[0]
        with patch.dict(main.os.environ,{"TTS_ALLOWED_ORIGINS":"*"}):
            self.assertEqual(main.allowed_origins(),list(main.DEFAULT_ORIGINS))
        r=await self.client.options("/api/tts",headers={"Origin":allowed,"Access-Control-Request-Method":"POST"})
        self.assertEqual(r.headers.get("access-control-allow-origin"),allowed)
        r=await self.client.options("/api/tts",headers={"Origin":"https://untrusted.example","Access-Control-Request-Method":"POST"})
        self.assertNotIn("access-control-allow-origin",r.headers)

    def test_admission_window_and_concurrency(self):
        gate=main.Admission()
        for i in range(main.MAX_CONCURRENT):
            self.assertTrue(gate.admit(str(i),now=0))
        self.assertFalse(gate.admit("extra",now=0))
        for _ in range(main.MAX_CONCURRENT):
            gate.release()
        for i in range(main.GLOBAL_LIMIT-main.MAX_CONCURRENT):
            self.assertTrue(gate.admit(f"ip-{i}",now=0))
            gate.release()
        self.assertFalse(gate.admit("another",now=0))
        self.assertTrue(gate.admit("another",now=60))
        gate.release()


if __name__ == "__main__":
    unittest.main()
