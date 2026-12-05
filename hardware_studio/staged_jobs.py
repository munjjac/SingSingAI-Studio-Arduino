"""Atomic, profile-local scratch checkpoints; never active project files."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

MAX_JOB_BYTES = 48 * 1024 * 1024


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf8')).hexdigest()


def continuation(prompt):
    return bool(re.match(r'^\s*(?:(?:코드(?:를)?\s*)?수정했어[.。!\s]*)?(?:이어서|계속|다시\s*시도|재시도)',prompt))


def context_guard(snapshot, revision, language):
    return digest({'snapshot':snapshot,'revision':revision,'language':language})


def matches_conversation(job, messages):
    if not job or job.get('status') != 'active':return False
    latest_user=next((m for m in reversed(messages) if m.get('role')=='user'),None)
    if not latest_user or latest_user.get('request_id')!=job.get('request_id'):return False
    assistant=next((m for m in reversed(messages) if m.get('role')=='assistant' and m.get('request_id')==job.get('request_id')),None)
    return not assistant or assistant.get('status') in ('needs_input','cancelled','error')


def public_job(job):
    state=deepcopy(job.get('progress') or {})
    state.update(state='needs_input',mode='planned',job_id=job['job_id'],checkpoint=True,
                 completed_steps=job.get('work',{}).get('cursor',0),request=job['request'])
    return state


class StagedJobStore:
    def __init__(self,root):
        self.root=Path(root)
        self.path=self.root/'active.json'

    def read(self):
        if not self.path.exists():return None
        try:
            if self.path.stat().st_size>MAX_JOB_BYTES:raise ValueError('size')
            envelope=json.loads(self.path.read_text(encoding='utf8'))
            job=envelope['job']
            if envelope.get('sha256')!=digest(job) or job.get('version')!=1:raise ValueError('integrity')
            if job.get('status')!='active':return None
            if not isinstance(job.get('work'),dict) or not isinstance(job.get('plan'),dict):raise ValueError('shape')
            return job
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise ValueError('단계별 작업 보관본이 손상되었거나 읽을 수 없습니다. 새 요청으로 다시 계획하세요. 현재 프로젝트는 유지합니다.') from exc

    def write(self,job):
        data=json.dumps({'sha256':digest(job),'job':job},ensure_ascii=False,separators=(',',':')).encode('utf8')
        if len(data)>MAX_JOB_BYTES:raise ValueError('단계별 작업 보관 용량을 초과했습니다. 현재 프로젝트는 유지합니다.')
        self.root.mkdir(parents=True,exist_ok=True)
        temporary=self.root/('pending-'+secrets.token_hex(8)+'.json')
        try:
            with temporary.open('xb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            os.replace(temporary,self.path)
        except OSError as exc:
            raise ValueError('검사한 단계의 작업본을 보관하지 못했습니다. 현재 프로젝트는 유지합니다.') from exc
        finally:
            if temporary.exists():temporary.unlink()

    def finish(self,job):
        self.write({'version':1,'status':'completed','job_id':job['job_id']})

    def clear(self):
        if self.path.exists():self.write({'version':1,'status':'superseded'})
