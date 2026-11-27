"""Fail-closed guide identity. No password/config reads, writes or new grants."""
from dataclasses import dataclass


@dataclass(frozen=True)
class GuideAccess:
    actor: str = ''
    representative: bool = False
    origin: str = 'unverified'


def from_authenticated_session(state, users):
    """Reuse the existing server login check. Existing users have no repair role.

    Usernames, session 'admin' flags, workflow read/send permissions and URL
    parameters are never interpreted as authority to request code changes.
    """
    from app_auth import session_valid
    if not session_valid(state, users):
        return GuideAccess()
    actor=state.get('username')
    if not isinstance(actor,str) or sum(u.get('username')==actor for u in users)!=1:
        return GuideAccess()
    return GuideAccess(actor,False,'existing-login-no-representative-authority')
