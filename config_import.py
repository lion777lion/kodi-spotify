"""Read the two setup fields only when explicitly selected in Settings."""
import json
import re
from pathlib import Path
from spotify_api import AUTH_DIR, Problem


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate field')
        result[key] = value
    return result


def read_config():
    path = AUTH_DIR / 'spotify-config.json'
    if path.is_symlink() or not path.is_file():
        raise Problem('Copy spotify-config.json to Downloads/LionStream on this Pi first.')
    try:
        with path.open('rb') as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise Problem('spotify-config.json exceeds 16 KB.')
        obj = json.loads(raw, object_pairs_hook=unique_fields)
    except OSError:
        raise Problem('Cannot read spotify-config.json in Downloads.') from None
    except (ValueError, RecursionError):
        raise Problem('Invalid spotify-config.json. Check the quotes, commas and duplicate fields.') from None
    if not isinstance(obj, dict) or set(obj) != {'client_id','soloist_api_key'}:
        raise Problem('Use exactly two fields: client_id and soloist_api_key.')
    client, key = obj['client_id'], obj['soloist_api_key']
    if not isinstance(client,str) or not re.fullmatch('[a-zA-Z0-9]{32}',client.strip()):
        raise Problem('Check client_id. It must contain 32 letters or digits.')
    if not isinstance(key,str) or not re.fullmatch(r'[!-~]+',key.strip()) or key.strip()==client.strip():
        raise Problem('Check soloist_api_key. Enter the Soloist API key on one line.')
    return client.strip(), key.strip()


def prepare_files():
    source = Path(__file__).resolve().parent
    if AUTH_DIR.is_symlink():
        raise Problem('Downloads/LionStream must be a regular folder.')
    try:
        AUTH_DIR.mkdir(parents=True,exist_ok=True)
        config = AUTH_DIR / 'spotify-config.json'
        if config.is_symlink() or (config.exists() and not config.is_file()):
            raise Problem('Expected a regular spotify-config.json file.')
        if not config.exists():
            with config.open('xb') as f:
                f.write((source / config.name).read_bytes())
        script = AUTH_DIR / 'Spotify-Authorize.ps1'
        content = (source / script.name).read_bytes()
        if script.is_symlink():
            raise Problem('Expected a regular Spotify-Authorize.ps1 file.')
        if not script.exists() or script.read_bytes() != content:
            import tempfile
            with tempfile.NamedTemporaryFile(dir=AUTH_DIR,delete=False) as out:
                out.write(content)
            temp = Path(out.name)
            temp.chmod(0o644)
            temp.replace(script)
        if script.read_bytes()!=content:
            raise Problem('Could not verify the PowerShell script.')
    except OSError as exc:
        raise Problem('Cannot prepare Downloads/LionStream: %s' % exc.strerror) from None
