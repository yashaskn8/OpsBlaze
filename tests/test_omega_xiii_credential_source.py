"""Independent, private temporary fixture files only."""
import pytest

from backend.settings import MAX_CREDENTIAL_FILE_BYTES, get_settings


@pytest.fixture(autouse=True)
def uncached():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_verified_file_preserves_env_precedence_and_structured_values(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path/".env").write_text("OPSBLAZE_LOCAL_TOKEN=dotenv-fixture\nOPSBLAZE_REVIEW_TOKEN=dotenv-review")
    path=tmp_path/"credentials"
    path.write_text('OPSBLAZE_LOCAL_TOKEN=file-fixture\nOPSBLAZE_REVIEW_TOKEN=file-review\n'
                    'OPSBLAZE_A2A_PEER_SHA256={"test":"test-revision"}\n')
    path.chmod(0o600)
    monkeypatch.setenv("OPSBLAZE_CREDENTIALS_FILE",str(path))
    monkeypatch.setenv("OPSBLAZE_LOCAL_TOKEN","environment-fixture")
    monkeypatch.delenv("OPSBLAZE_REVIEW_TOKEN",raising=False)
    monkeypatch.delenv("OPSBLAZE_A2A_PEER_SHA256",raising=False)
    settings=get_settings()
    assert settings.local_token=="environment-fixture"
    assert settings.review_token=="file-review"
    assert settings.a2a_peer_sha256=={"test":"test-revision"}


@pytest.mark.parametrize("contents,error",[(b"#"*(MAX_CREDENTIAL_FILE_BYTES+1),"size limit"),(b"\xff","UTF-8")],
                         ids=["oversize-file","invalid-encoding"])
def test_invalid_credential_files_fail_closed_without_secret_output(tmp_path,monkeypatch,contents,error):
    path=tmp_path/"fixture";path.write_bytes(contents);path.chmod(0o600)
    monkeypatch.setenv("OPSBLAZE_CREDENTIALS_FILE",str(path))
    with pytest.raises(ValueError,match=error):
        get_settings()
