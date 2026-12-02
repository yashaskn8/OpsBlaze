"""Operator-only retention for a private, single-signer shadow model archive.

The active configuration is supplied independently. Never run alongside
rotation or with a directory writable by another principal.
"""

import argparse
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

from backend.evaluation.model_manifest import (
    read_bounded,
    read_envelope,
    verify_manifest,
)
from backend.evaluation.shadow_ml import MAX_FILE, read_json, validate_artifact
from backend.evaluation.shadow_window import approved_model

MAX_ENTRIES = 64
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_GRACE_DAYS = 30
NAME = re.compile(r'([1-9][0-9]{0,17})\.(manifest|model)\.json\Z')


def file_identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('archive requires ordinary single-link files')
    if os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ValueError('archive file is not exclusively operator controlled')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def inventory(root):
    root = Path(root).absolute()
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or root.resolve() != root
            or (os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
        raise ValueError('archive must be a private ordinary directory')
    files, total = {}, 0
    for path in root.iterdir():
        match = NAME.fullmatch(path.name)
        if not match or len(files) >= MAX_ENTRIES:
            raise ValueError('unexpected or excessive archive entries')
        identity = file_identity(path)
        total += identity[2]
        if total > MAX_ARCHIVE_BYTES:
            raise ValueError('archive exceeds inventory byte limit')
        files[(int(match[1]), match[2])] = (path, identity)
    return root, files


def retention_plan(args, *, now):
    if (type(now) is not int or now < 0 or type(args.grace_days) is not int
            or not 0 <= args.grace_days <= MAX_GRACE_DAYS):
        raise ValueError('invalid retention policy')
    _, active = approved_model(args)
    if not active['issued_at'] <= now < active['expires_at']:
        raise ValueError('active approval is not current')
    root, files = inventory(args.archive)
    public = read_bounded(args.public_key, 32)
    for path in (args.artifact, args.manifest, args.public_key):
        if Path(path).resolve().is_relative_to(root):
            raise ValueError('active configuration must be outside archive')
    generations = sorted({generation for generation, _ in files})
    records, candidates = [], []
    for generation in generations:
        if (generation, 'manifest') not in files:
            raise ValueError('archive model missing signed manifest')
        manifest_path, manifest_identity = files[(generation, 'manifest')]
        envelope = read_envelope(manifest_path)
        payload = envelope.get('payload') if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise ValueError('invalid archive manifest')
        # Verify historical authenticity at issuance, not current execution authority.
        approval = verify_manifest(envelope, public, key_pin=args.key_pin, generation=generation,
                                   artifact_pin=payload.get('artifact_sha256'),
                                   dataset_pin=payload.get('dataset_sha256'), now=payload.get('issued_at'))
        if approval['issued_at'] > now or file_identity(manifest_path) != manifest_identity:
            raise ValueError('future or changed archive manifest')
        pin = approval['artifact_sha256']
        if generation == args.generation and pin != args.pin:
            raise ValueError('conflicting active generation')
        protected = generation >= args.generation or pin == args.pin
        expired = now >= approval['expires_at'] + args.grace_days * 86400
        model_entry = files.get((generation, 'model'))
        if model_entry is None:
            if protected or not expired:
                raise ValueError('protected or unexpired archive model missing')
            state = 'MANIFEST_ONLY'
        else:
            path, identity = model_entry
            if identity[2] > MAX_FILE:
                raise ValueError('archive artifact exceeds size limit')
            model = read_json(path)
            validate_artifact(model, pin)
            if model['dataset_sha256'] != approval['dataset_sha256'] or file_identity(path) != identity:
                raise ValueError('archive artifact changed or dataset mismatch')
            state = 'PROTECTED' if protected else 'RETAINED' if not expired else 'ELIGIBLE'
            if state == 'ELIGIBLE':
                candidates.append((path, identity))
        records.append({'generation': generation, 'artifact_sha256': pin,
                        'expires_at': approval['expires_at'], 'state': state})
    return {'scope': 'SHADOW_ARCHIVE_RETENTION', 'promotion_eligible': False,
            'active_generation': args.generation, 'grace_days': args.grace_days,
            'records': records, 'eligible_count': len(candidates)}, candidates, files


def retain(args, *, now=None):
    now = int(time.time()) if now is None else now
    report, candidates, files = retention_plan(args, now=now)
    removed = 0
    if args.apply:
        # Revalidate all files and active approval before the first deletion.
        again, again_candidates, again_files = retention_plan(args, now=now)
        if (again, again_candidates, again_files) != (report, candidates, files):
            raise ValueError('retention inputs changed')
        for path, identity in candidates:
            if file_identity(path) != identity:
                raise ValueError('archive changed before retention')
            path.unlink()
            removed += 1
    return {**report, 'applied': args.apply, 'removed_count': removed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive', 'artifact', 'pin', 'manifest', 'public-key', 'key-pin'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--generation', type=int, required=True)
    parser.add_argument('--grace-days', type=int, default=7)
    parser.add_argument('--apply', action='store_true', help='remove eligible archived payloads only')
    args = parser.parse_args()
    try:
        print(json.dumps(retain(args), allow_nan=False))
    except (ValueError, OSError, TypeError, RecursionError, KeyError):
        print('Shadow archive retention unavailable; inspect private archive and policy.', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
