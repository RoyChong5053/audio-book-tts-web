"""tts.endpoint 归一化 + 错误分类。"""

from app.tts import endpoint, is_transport_error, api_root
import httpx


class TestEndpoint:

    def test_bare_host(self):
        assert endpoint("http://h:1", "audio/speech", "/audio/speech") == "http://h:1/v1/audio/speech"

    def test_v1_suffix(self):
        assert endpoint("http://h:1/v1", "audio/speech", "/audio/speech") == "http://h:1/v1/audio/speech"

    def test_full_endpoint_passthrough(self):
        url = "http://h:1/v1/audio/speech"
        assert endpoint(url, "audio/speech", "/audio/speech") == url

    def test_trailing_slash(self):
        assert endpoint("http://h:1/", "audio/speech", "/audio/speech") == "http://h:1/v1/audio/speech"

    def test_empty(self):
        assert endpoint("", "audio/speech", "/audio/speech") == ""

    def test_api_root(self):
        assert api_root("http://h:1/v1/audio/speech") == "http://h:1"
        assert api_root("http://h:1") == "http://h:1"


class TestTransportError:

    def test_connect_error_is_transport(self):
        assert is_transport_error(httpx.ConnectError("x"))

    def test_tts_error_is_not(self):
        from app.tts import TtsError

        assert not is_transport_error(TtsError("HTTP 401"))

    def test_os_error_is_transport(self):
        assert is_transport_error(OSError("reset"))