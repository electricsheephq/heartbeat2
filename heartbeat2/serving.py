"""Does this process's gateway serve a plugin manager's profile?

Hermes publishes its gateway injector onto every plugin manager the process
knows, including profiles a boot preflight loaded but this gateway does not
serve, so the injector alone does not prove ownership. The injector's owner
(the gateway runner) answers with the rule Hermes itself uses to route plugin
injections. That rule lists the profiles on disk, so a multiplex host must also
have admitted the home: it skips a profile that still runs its own gateway. The
served set changes at runtime, so callers ask on every step.
"""
import logging
import math
import os
import sys

LOG=logging.getLogger('heartbeat2')
SERVED,BACKEND,FOREIGN,UNKNOWN,NO_GATEWAY='served','backend','foreign','unknown','no_gateway'
REASONS={FOREIGN:'this gateway does not serve this profile',
         UNKNOWN:'cannot tell whether this gateway serves this profile',
         NO_GATEWAY:'no gateway in this process'}
_WARNED=set()
_EXITING=False
_SHUTDOWN_CALLERS=frozenset({'_stop_turns_before_exit','_shutdown_sessions','_handle_exit_flush_signal'})
# On Linux psutil derives the start timestamp from the wall-clock boot time.
CREATE_TIME_TOLERANCE_S=2


def exiting() -> bool:
    return _EXITING


def note_stop_caller():
    """Latch backend shutdown for finalizers running on another thread."""
    global _EXITING
    if _EXITING: return
    # Hermes dispatches this hook synchronously with the same payload as Stop.
    try:
        frame=sys._getframe(1)
        for _ in range(40):
            if frame is None: break
            code=frame.f_code
            if code.co_name in _SHUTDOWN_CALLERS and 'tui_gateway' in code.co_filename.replace('\\','/').split('/'):
                _EXITING=True
                return
            frame=frame.f_back
    except Exception:
        # If frames are unavailable, preserve ordinary stop handling.
        return


def _reset_exiting_for_tests():
    global _EXITING
    _EXITING=False


def pid_alive(pid):
    if not pid or pid <= 0: return False
    try: os.kill(pid,0)
    except ProcessLookupError: return False
    except PermissionError: pass  # The process exists even if we cannot signal it.
    return True


def _start_timestamp(value):
    try: value=float(value)
    except (TypeError, ValueError, OverflowError): return None
    return value if math.isfinite(value) else None


def _create_time(psutil, pid):
    try: return _start_timestamp(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied, OSError, RuntimeError):
        return None


def process_nonce():
    """One random id per interpreter. Kept on sys, so it survives Hermes re-executing this module on a plugin reload
    and is fresh in any new process or after exec (#262)."""
    nonce=getattr(sys,'_heartbeat2_process_nonce',None)
    if not nonce:
        import uuid
        # setdefault publishes one value atomically, so concurrent first calls (two profiles bootstrapping) agree.
        nonce=vars(sys).setdefault('_heartbeat2_process_nonce',uuid.uuid4().hex)
    return nonce


def held_locks():
    """Poller lock files this process holds, from acquire to release. Kept on sys for the same reason as the nonce: a
    tick stuck across a plugin reload still holds its lock, and the reloaded module must know it is ours (#388)."""
    return vars(sys).setdefault('_heartbeat2_held_locks',set())


class TurnState:
    """Intake's per-turn data, with no references to the runtime that created it."""

    def __init__(self):
        self.flights={}
        self.children={}
        self.bindings={}
        self.turns={}
        self.anchors={}
        self.inbounds=set()
        self.owner_turns={}


def gateway_turn_state(db_path):
    """Share the Store lock and Intake state across reloads of this gateway view."""
    from threading import RLock

    # This entry outlives the module code across reloads. Add new state lazily.
    registry=vars(sys).setdefault('_heartbeat2_gateway_turn_state_v1',{})
    key=(db_path.resolve(),'gateway')
    entry=registry.get(key)
    if entry is None:
        entry=registry.setdefault(key,(RLock(),TurnState()))
    return entry


def backend_epoch(nonce):
    pid=os.getpid()
    try: import psutil
    except ImportError: created=None
    else: created=_create_time(psutil,pid)
    return f'{pid}:{created if created is not None else ""}:{nonce}'


def backend_epoch_alive(epoch, *, pid=None, create_time_tolerance=CREATE_TIME_TOLERANCE_S):
    owner,_,identity=(epoch or '').partition(':')
    if not owner.isdecimal(): return False
    owner=int(owner)
    if (pid is not None and owner!=pid) or not pid_alive(owner): return False
    # Preserve live work when a legacy epoch or failed inspection cannot disprove ownership.
    created,sep,_=identity.partition(':')
    recorded=_start_timestamp(created) if sep else None
    if recorded is None: return True
    try: import psutil
    except ImportError: return True
    current=_create_time(psutil,owner)
    if current is None: return pid_alive(owner)
    return abs(recorded-current)<=create_time_tolerance


def state(manager):
    """SERVED, BACKEND, FOREIGN, UNKNOWN (treat as foreign) or NO_GATEWAY."""
    if manager is None or getattr(manager,'_cli_ref',None) is not None:
        return NO_GATEWAY
    if not getattr(manager,'has_gateway_message_injector',False):
        return BACKEND if getattr(manager,'has_tui_message_injector',False) else NO_GATEWAY
    injector=getattr(manager,'_gateway_message_injector',())  # Read once: shutdown clears it to None.
    if injector is None: return NO_GATEWAY
    try:
        owner=injector[0]
        if owner._served_profile_for_home(manager.home_path) is None: return FOREIGN
        if getattr(getattr(owner,'config',None),'multiplex_profiles',False):
            homes=owner._served_profile_homes
            if homes is None: return FOREIGN
            from hermes_constants import hermes_home_key
            key=hermes_home_key(manager.home_path)
            if not any(hermes_home_key(home)==key for home in tuple(homes.values())): return FOREIGN
        return SERVED
    except Exception:
        key=str(getattr(manager,'scope_key',''))
        if key not in _WARNED:
            _WARNED.add(key)
            LOG.warning('heartbeat2 cannot tell whether this gateway serves %s; staying inactive',key,exc_info=True)
        return UNKNOWN


def foreign(manager):
    """A gateway runs here but does not (provably) serve this profile."""
    return state(manager) in (FOREIGN,UNKNOWN)
