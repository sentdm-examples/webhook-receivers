import base64
import os
import socket
import stat
import subprocess
from pathlib import Path

import pytest

from conftest import STACKS, admin, build_cli, deliver, message_event, start_server
from fake_secret import fake_whsec
from fake_sent import FakeSent

API_KEY = "test-key-for-the-fake-api"
SECRET_FROM_SENT = fake_whsec("test-secret-from-sent-dm")
SHOP_URL = "https://maple-street-goods.example"


@pytest.fixture(scope="module")
def fake():
    server = FakeSent().start()
    yield server
    server.stop()


@pytest.fixture(autouse=True)
def reset(fake):
    fake.requests.clear()
    fake.webhooks.clear()
    fake.create_status = fake.list_status = fake.test_status = 200
    fake.create_body = fake.test_body = None
    fake.page_size = 2


@pytest.fixture(params=STACKS)
def stack(request):
    return request.param


class Result:
    def __init__(self, process: subprocess.CompletedProcess, folder: Path) -> None:
        self.code = process.returncode
        self.out = process.stdout
        self.err = process.stderr
        self.folder = folder

    @property
    def env_file(self) -> str | None:
        path = self.folder / ".env"
        return path.read_text() if path.exists() else None


def run_cli(stack: str, workdir: Path, fake: FakeSent, folder: Path, *args: str, key: str | None = API_KEY, base_url: str | None = None, dotenv: str | bytes | None = None, mode: int = 0o644, **env: str) -> Result:
    if dotenv is not None:
        path = folder / ".env"
        path.write_bytes(dotenv.encode() if isinstance(dotenv, str) else dotenv)
        path.chmod(mode)
    full = {name: value for name, value in os.environ.items() if not name.startswith("SENT_")}
    full["SENT_BASE_URL"] = base_url or fake.url
    if key is not None:
        full["SENT_DM_API_KEY"] = key
    full.update(env)
    process = subprocess.run([*build_cli(stack, workdir), *args], cwd=folder, env=full, capture_output=True, text=True, timeout=120)
    return Result(process, folder)


def one_line(text: str) -> str:
    lines = text.strip().splitlines()
    assert len(lines) == 1, text
    return lines[0]


# ---------------------------------------------------------------------------
# register
# ---------------------------------------------------------------------------


def test_register_sends_the_documented_request_and_saves_the_secret(stack, workdir, fake, tmp_path):
    result = run_cli(stack, workdir, fake, tmp_path, "register", f"{SHOP_URL}")
    assert result.code == 0, result.err
    assert result.out.splitlines() == [f"Webhook registered: {SHOP_URL}/webhooks/sent", "The signing secret was saved to .env as SENT_DM_WEBHOOK_SECRET."]
    assert result.err == ""
    assert result.env_file == f"SENT_DM_WEBHOOK_SECRET={SECRET_FROM_SENT}\n"
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    (request,) = fake.requests
    assert (request["method"], request["path"]) == ("POST", "/v3/webhooks")
    assert request["headers"]["x-api-key"] == API_KEY
    assert request["headers"]["content-type"].startswith("application/json")
    assert request["body"] == {"display_name": "Webhook receiver", "endpoint_url": f"{SHOP_URL}/webhooks/sent", "event_types": ["message", "contact", "templates", "channel"]}


@pytest.mark.parametrize(
    "args,expected",
    [
        (["--events", "message,link"], ["message", "link"]),
        (["--events=message,link"], ["message", "link"]),
        (["--events", " message , ,call,"], ["message", "call"]),
        (["--events", "templates"], ["templates"]),
        (["--events", "message.delivered,message.failed"], ["message.delivered", "message.failed"]),
    ],
)
@pytest.mark.parametrize("flag_first", [False, True])
def test_register_reads_the_event_list_from_either_side_of_the_address(stack, workdir, fake, tmp_path, args, expected, flag_first):
    order = [*args, SHOP_URL] if flag_first else [SHOP_URL, *args]
    result = run_cli(stack, workdir, fake, tmp_path, "register", *order)
    assert result.code == 0, result.err
    assert fake.requests[0]["body"]["event_types"] == expected


@pytest.mark.parametrize(
    "address,expected",
    [
        (f"{SHOP_URL}/", f"{SHOP_URL}/webhooks/sent"),
        (f"{SHOP_URL}///", f"{SHOP_URL}/webhooks/sent"),
        (f"{SHOP_URL}/hooks", f"{SHOP_URL}/hooks/webhooks/sent"),
        (f"{SHOP_URL}/hooks/", f"{SHOP_URL}/hooks/webhooks/sent"),
        ("https://localhost:8443", "https://localhost:8443/webhooks/sent"),
        ("https://203.0.113.7:3000/", "https://203.0.113.7:3000/webhooks/sent"),
    ],
)
def test_register_builds_the_webhook_address_from_the_public_address(stack, workdir, fake, tmp_path, address, expected):
    assert run_cli(stack, workdir, fake, tmp_path, "register", address).code == 0
    assert fake.requests[0]["body"]["endpoint_url"] == expected


@pytest.mark.parametrize("address", ["http://maple-street-goods.example", "maple-street-goods.example", "ftp://maple-street-goods.example", "HTTPS://maple-street-goods.example", "", "//maple-street-goods.example"])
def test_register_refuses_an_address_that_does_not_start_with_https(stack, workdir, fake, tmp_path, address):
    result = run_cli(stack, workdir, fake, tmp_path, "register", address)
    assert result.code == 1 and result.out == ""
    assert one_line(result.err) == "The address must start with https://."
    assert fake.requests == [] and result.env_file is None


def test_register_without_an_address_or_with_an_empty_event_list_is_a_usage_error(stack, workdir, fake, tmp_path):
    for args in (["register"], ["register", "--events", "a"], ["register", SHOP_URL, "--events", ""], ["register", SHOP_URL, "--events", " , "], ["register", SHOP_URL, "--events"]):
        result = run_cli(stack, workdir, fake, tmp_path, *args)
        assert result.code == 1, args
        assert result.out == "", args
        assert one_line(result.err), args
    assert fake.requests == []


@pytest.mark.parametrize("args", [[], ["frobnicate"], ["REGISTER", SHOP_URL], ["register-now", SHOP_URL]])
def test_an_unknown_command_prints_the_usage_and_exits_1(stack, workdir, fake, tmp_path, args):
    result = run_cli(stack, workdir, fake, tmp_path, *args)
    assert result.code == 1 and result.out == ""
    assert one_line(result.err).startswith("Usage:")
    assert fake.requests == []


def test_a_missing_api_key_is_reported_before_anything_is_sent(stack, workdir, fake, tmp_path):
    for command in (["register", SHOP_URL], ["test"]):
        result = run_cli(stack, workdir, fake, tmp_path, *command, key=None)
        assert result.code == 1 and result.out == ""
        assert one_line(result.err) == "SENT_DM_API_KEY is not set. Add it to .env first."
    empty = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, key="")
    assert empty.code == 1 and one_line(empty.err) == "SENT_DM_API_KEY is not set. Add it to .env first."
    assert fake.requests == []


def test_the_api_key_can_come_from_the_env_file_and_the_environment_wins(stack, workdir, fake, tmp_path):
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, key=None, dotenv="SENT_DM_API_KEY=key-from-the-file\n")
    assert result.code == 0, result.err
    assert fake.requests[-1]["headers"]["x-api-key"] == "key-from-the-file"
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, key="key-from-the-environment", dotenv="SENT_DM_API_KEY=key-from-the-file\n")
    assert result.code == 0
    assert fake.requests[-1]["headers"]["x-api-key"] == "key-from-the-environment"
    quoted = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, key=None, dotenv='export SENT_DM_API_KEY="key with spaces"  # note\n')
    assert quoted.code == 0
    assert fake.requests[-1]["headers"]["x-api-key"] == "key with spaces"


def test_the_secret_replaces_the_old_value_in_place_and_keeps_the_other_lines(stack, workdir, fake, tmp_path):
    original = "# receiver settings\nADMIN_TOKEN=abc\nSENT_DM_WEBHOOK_SECRET=whsec_old\nPORT=3000\n"
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv=original)
    assert result.code == 0, result.err
    assert result.env_file == f"# receiver settings\nADMIN_TOKEN=abc\nSENT_DM_WEBHOOK_SECRET={SECRET_FROM_SENT}\nPORT=3000\n"


@pytest.mark.parametrize(
    "original,expected",
    [
        ("", "{line}\n"),
        ("\n", "{line}\n"),
        ("A=1", "A=1\n{line}\n"),
        ("A=1\n", "A=1\n{line}\n"),
        ("A=1\n\n\n", "A=1\n{line}\n"),
        ("export SENT_DM_WEBHOOK_SECRET=whsec_old\nA=1\n", "{line}\nA=1\n"),
        ("  SENT_DM_WEBHOOK_SECRET = whsec_old\nA=1\n", "{line}\nA=1\n"),
        ("SENT_DM_WEBHOOK_SECRET=a\nA=1\nSENT_DM_WEBHOOK_SECRET=b\n", "{line}\nA=1\n{line}\n"),
        ("# SENT_DM_WEBHOOK_SECRET=commented\nA=1\n", "# SENT_DM_WEBHOOK_SECRET=commented\nA=1\n{line}\n"),
        ("SENT_DM_WEBHOOK_SECRET_OLD=x\n", "SENT_DM_WEBHOOK_SECRET_OLD=x\n{line}\n"),
        ("MY_SENT_DM_WEBHOOK_SECRET=x\n", "MY_SENT_DM_WEBHOOK_SECRET=x\n{line}\n"),
        ('A="two words"\nB=\'x # y\'\n', 'A="two words"\nB=\'x # y\'\n{line}\n'),
    ],
)
def test_the_env_file_writer_handles_the_shapes_a_real_file_has(stack, workdir, fake, tmp_path, original, expected):
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv=original)
    assert result.code == 0, result.err
    assert result.env_file == expected.format(line=f"SENT_DM_WEBHOOK_SECRET={SECRET_FROM_SENT}")


def test_a_windows_env_file_keeps_its_other_lines(stack, workdir, fake, tmp_path):
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv="A=1\r\nSENT_DM_WEBHOOK_SECRET=old\r\nB=2\r\n")
    assert result.code == 0, result.err
    lines = result.env_file.replace("\r", "").splitlines()
    assert lines == ["A=1", f"SENT_DM_WEBHOOK_SECRET={SECRET_FROM_SENT}", "B=2"]


@pytest.mark.parametrize("secret", ["whsec_a$&b", "whsec_back\\slash\\n", "whsec_it's \"quoted\"", "whsec_$1$2${HOME}", "whsec_x=y==", "whsec_tilde~and`tick`"])
def test_secrets_with_shell_and_replacement_characters_are_written_literally(stack, workdir, fake, tmp_path, secret):
    fake.create_body = {"success": True, "data": {"id": "wh_1", "signing_secret": secret}}
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv="SENT_DM_WEBHOOK_SECRET=old\n")
    assert result.code == 0, result.err
    assert result.env_file == f"SENT_DM_WEBHOOK_SECRET={secret}\n"


@pytest.mark.parametrize("mode", [0o644, 0o666, 0o600, 0o400])
def test_the_env_file_ends_up_private_whatever_it_was_before(stack, workdir, fake, tmp_path, mode):
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv="A=1\n", mode=0o600)
    (tmp_path / ".env").chmod(mode | 0o200)
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL)
    assert result.code == 0, result.err
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to a read-only file")
def test_a_write_failure_after_the_webhook_was_created_is_explained(stack, workdir, fake, tmp_path):
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv="A=1\n", mode=0o400)
    assert result.code == 1 and result.out == ""
    message = one_line(result.err)
    assert f"The webhook was created at {SHOP_URL}/webhooks/sent, but .env could not be written" in message
    assert "SENT_DM_WEBHOOK_SECRET" in message and SECRET_FROM_SENT not in message
    assert (tmp_path / ".env").read_text() == "A=1\n"


def test_a_response_without_a_signing_secret_is_reported_and_nothing_is_written(stack, workdir, fake, tmp_path):
    for body in ({"success": True, "data": {"id": "wh_1"}}, {"success": True, "data": {"id": "wh_1", "signing_secret": ""}}, {"success": True, "data": None}, {"success": True}):
        fake.create_body = body
        result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL)
        assert result.code == 1 and result.out == ""
        assert one_line(result.err) == "Sent did not return a signing secret."
        assert result.env_file is None


@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_api_key_is_explained_and_nothing_is_written(stack, workdir, fake, tmp_path, status):
    fake.create_status = fake.list_status = fake.test_status = status
    for command in (["register", SHOP_URL], ["test"]):
        result = run_cli(stack, workdir, fake, tmp_path, *command)
        assert result.code == 1 and result.out == ""
        assert one_line(result.err) == "Sent rejected the API key. Check SENT_DM_API_KEY."
    assert (tmp_path / ".env").exists() is False


def test_an_api_error_shows_the_status_and_the_message_from_sent(stack, workdir, fake, tmp_path):
    fake.create_status = 422
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL)
    assert result.code == 1 and result.out == ""
    assert one_line(result.err) == "Sent returned an error (status 422): endpoint_url is not valid"
    assert result.env_file is None
    fake.error_body = {"unexpected": "shape"}
    try:
        result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL)
    finally:
        fake.error_body = {"success": False, "error": {"code": "VALIDATION_001", "message": "endpoint_url is not valid"}}
    assert one_line(result.err) == "Sent returned an error (status 422)."


def test_a_server_error_is_reported_with_its_status(stack, workdir, fake, tmp_path):
    fake.create_status = 500
    result = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL)
    assert result.code == 1
    assert one_line(result.err).startswith("Sent returned an error (status 500)")
    assert result.env_file is None


def test_an_unreachable_api_is_reported_in_one_sentence(stack, workdir, fake, tmp_path):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    for command in (["register", SHOP_URL], ["test"]):
        result = run_cli(stack, workdir, fake, tmp_path, *command, base_url=f"http://127.0.0.1:{port}")
        assert result.code == 1 and result.out == ""
        assert one_line(result.err) == "Could not reach the Sent API."


# ---------------------------------------------------------------------------
# test
# ---------------------------------------------------------------------------


def test_the_test_command_picks_the_newest_webhook_across_every_page(stack, workdir, fake, tmp_path):
    fake.add_webhook("wh_oldest", "2026-10-01T10:00:00Z", "https://one.example/webhooks/sent")
    fake.add_webhook("wh_second", "2026-10-02T10:00:00Z", "https://two.example/webhooks/sent")
    fake.add_webhook("wh_third", "2026-10-03T10:00:00Z", "https://three.example/webhooks/sent")
    fake.add_webhook("wh_newest", "2026-11-03T10:00:00Z", "https://four.example/webhooks/sent")
    fake.add_webhook("wh_fifth", "2026-10-05T10:00:00Z", "https://five.example/webhooks/sent")
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 0, result.err
    assert one_line(result.out) == "Test delivery sent to https://four.example/webhooks/sent. Test event queued for delivery"
    assert result.err == ""
    pages = [r["query"].get("page") for r in fake.requests if r["method"] == "GET"]
    assert pages in (["1", "2", "3"], [None, "2", "3"])
    (post,) = [r for r in fake.requests if r["method"] == "POST"]
    assert post["path"] == "/v3/webhooks/wh_newest/test"
    assert post["body"] == {"event_type": "message.delivered"}
    assert post["headers"]["x-api-key"] == API_KEY
    assert result.env_file is None


def test_the_test_command_compares_times_and_not_text(stack, workdir, fake, tmp_path):
    fake.page_size = 10
    fake.add_webhook("wh_whole_second", "2026-11-03T10:00:00Z")
    fake.add_webhook("wh_fraction", "2026-11-03T10:00:00.5Z")
    assert run_cli(stack, workdir, fake, tmp_path, "test").code == 0
    assert fake.requests[-1]["path"] == "/v3/webhooks/wh_fraction/test"
    fake.add_webhook("wh_offset", "2026-11-03T04:30:00-06:00")
    assert run_cli(stack, workdir, fake, tmp_path, "test").code == 0
    assert fake.requests[-1]["path"] == "/v3/webhooks/wh_offset/test"


def test_the_test_command_with_one_webhook_and_with_ties(stack, workdir, fake, tmp_path):
    fake.page_size = 10
    fake.add_webhook("wh_only", "2026-11-03T10:00:00Z")
    assert run_cli(stack, workdir, fake, tmp_path, "test").code == 0
    assert fake.requests[-1]["path"] == "/v3/webhooks/wh_only/test"
    fake.add_webhook("wh_tie", "2026-11-03T10:00:00Z")
    assert run_cli(stack, workdir, fake, tmp_path, "test").code == 0
    assert fake.requests[-1]["path"] == "/v3/webhooks/wh_only/test"


def test_the_test_command_without_any_webhook_says_to_register_first(stack, workdir, fake, tmp_path):
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 1 and result.out == ""
    assert one_line(result.err) == "No webhook is registered yet. Run the register command first."
    assert [r["method"] for r in fake.requests] == ["GET"]


def test_a_failed_test_delivery_exits_1_and_shows_the_reason(stack, workdir, fake, tmp_path):
    fake.add_webhook("wh_a", "2026-11-01T10:00:00Z", "https://one.example/webhooks/sent")
    fake.test_body = {"success": True, "data": {"success": False, "message": "Endpoint answered 503"}}
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 1 and result.out == ""
    assert one_line(result.err) == "The test delivery to https://one.example/webhooks/sent failed. Endpoint answered 503"
    fake.test_body = {"success": True, "data": {"success": False}}
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert one_line(result.err) == "The test delivery to https://one.example/webhooks/sent failed."


def test_a_test_result_that_does_not_say_success_is_not_treated_as_success(stack, workdir, fake, tmp_path):
    fake.add_webhook("wh_a", "2026-11-01T10:00:00Z")
    fake.test_body = {"success": True, "data": {"message": "queued"}}
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 1 and result.out == ""
    fake.test_body = {"success": True, "data": None}
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 1 and one_line(result.err) == "Sent did not return a test result."


def test_a_successful_test_without_a_message_prints_only_the_address(stack, workdir, fake, tmp_path):
    fake.add_webhook("wh_a", "2026-11-01T10:00:00Z", "https://one.example/webhooks/sent")
    fake.test_body = {"success": True, "data": {"success": True}}
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 0 and one_line(result.out) == "Test delivery sent to https://one.example/webhooks/sent."


def test_a_webhook_without_a_creation_time_still_works(stack, workdir, fake, tmp_path):
    fake.page_size = 10
    fake.webhooks.extend([{"id": "wh_undated", "endpoint_url": "https://one.example/webhooks/sent"}, {"id": "wh_dated", "created_at": "2026-11-01T10:00:00Z", "endpoint_url": "https://two.example/webhooks/sent"}, {"endpoint_url": "https://three.example/webhooks/sent"}])
    result = run_cli(stack, workdir, fake, tmp_path, "test")
    assert result.code == 0, result.err
    assert fake.requests[-1]["path"] == "/v3/webhooks/wh_dated/test"


# ---------------------------------------------------------------------------
# register and then run the receiver with the saved secret
# ---------------------------------------------------------------------------


def test_the_receiver_accepts_deliveries_signed_with_the_secret_that_register_saved(stack, workdir, fake, tmp_path):
    secret = "whsec_" + base64.b64encode(b"secret-from-register").decode()
    fake.create_body = {"success": True, "data": {"id": "wh_1", "signing_secret": secret}}
    registered = run_cli(stack, workdir, fake, tmp_path, "register", SHOP_URL, dotenv="ADMIN_TOKEN=from-the-env-file\n")
    assert registered.code == 0, registered.err
    server = start_server(stack, workdir, cwd=tmp_path, SENT_DM_WEBHOOK_SECRET=None, ADMIN_TOKEN=None)
    try:
        document = message_event("0b8a6d4e-0000-4000-8000-000000000001", "DELIVERED", 1)
        assert deliver(server, document, secret=secret).json()["result"] == "processed"
        assert deliver(server, document).status_code == 401
        assert admin(server, "/api/stats", token="from-the-env-file").json()["events"] == 1
    finally:
        server.stop()
