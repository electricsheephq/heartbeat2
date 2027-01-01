"""Import-light registration; profile-bound work starts only in the bootstrap.

One daemon per immutable manager scope, with cross-process flocks for gateway
and standalone backend scheduling. Other hosts may still write inbox events.
A gateway that does not serve the profile (Hermes loads every profile's plugins
at boot) opens nothing, holds no lock and delivers nothing for it.
"""
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import importlib.util
import inspect
import logging
import json
import threading
from . import serving

LOG=logging.getLogger('heartbeat2')
PLUGIN_ROOT=Path(__file__).resolve().parents[1]
# Every module of the plugin. A runtime imports them all up front, so plugin files replaced under a running process (an
# upgrade without a reload) stay inert until the restart instead of mixing old and new modules (#207).
MODULES=('bridge','cache','clock','commands','delivery','desk','fallback','governor','grants','intake','model','notifier','own_time_file','policy','poller',
         'probes','schedule','serving','store','tool','tui_probe','voice_bridge','wake_text')


def installed_version():
    # Read at import: an unreadable or undecodable manifest must never stop the plugin loading, whatever the host locale.
    try:
        import re
        match=re.search(r'^version:\s*"?([^"\n]+)',(PLUGIN_ROOT/'plugin.yaml').read_text(encoding='utf-8'),re.M)
        return match.group(1).strip() if match else None
    except (OSError, ValueError):
        return None


LOADED_VERSION=installed_version()


def load_all():
    import importlib
    for name in MODULES: importlib.import_module('.'+name,__package__)


def version_skew():
    """A status line when newer plugin files are installed than this process runs, else ''."""
    installed=installed_version()
    if not installed or not LOADED_VERSION or installed==LOADED_VERSION: return ''
    return f'Upgrade pending: {installed} is installed but {LOADED_VERSION} is running; restart Hermes to finish the upgrade.'


_RUNTIMES={}
_GUARD=threading.RLock()
HOOKS=('pre_gateway_dispatch','gateway_platform_event','pre_llm_call',
       'pre_api_request','post_api_request','transform_llm_output','on_session_end','agent_loop_stopped',
       'on_session_reset','kanban_task_completed','kanban_task_blocked',
       'on_kanban_worker_exited','subagent_start','subagent_stop','api_request_error','pre_tool_call')
EVENTS={'kanban_task_completed':'kanban_completed','kanban_task_blocked':'kanban_blocked',
        'on_kanban_worker_exited':'kanban_worker_exited','subagent_stop':'subagent_done',
        'api_request_error':'api_error'}


JOB_CHANGE_REFUSED=('Nothing was saved. In a turn you started yourself, Hermes would show the owner a card for this and hold the chat '
                    'until they tap it. Do not retry, and do not remove a job to replace it. If this matters, ask the owner in your '
                    'reply (respond with notify=true), and put the question in the summary too: while messages are held, only '
                    'the summary reaches them. Do it when they answer.')


@lru_cache(maxsize=1)
def job_cards():
    """Hermes asks the owner on a card before a model changes a scheduled job (v1.1.0 and later)."""
    try: return importlib.util.find_spec('tools.cronjob_consent') is not None
    except Exception: return False  # Runs while the plugin registers; it must never keep it from loading.


@contextmanager
def home_scope(home):
    reset=token=None
    try:
        from hermes_constants import set_hermes_home_override,reset_hermes_home_override
        token=set_hermes_home_override(home)
        reset=reset_hermes_home_override
    except Exception:
        pass
    try: yield
    finally:
        if reset is not None: reset(token)


class Runtime:
    def __init__(self,ctx,*,clock=None,bootstrap_interval=2,tick_interval=5):
        from .clock import SystemClock
        self.ctx=ctx
        self.home=Path(ctx._manager.home_path)
        self.scope=ctx._manager.scope_key
        self.clock=clock or SystemClock()
        self.boot_at=self.clock.now()
        self.settings_error=''
        self._last_good=None
        self.zone_read=False  # whether the last lookup of Hermes' zone worked
        self._policy_lock=threading.Lock()
        self.bootstrap_interval,self.tick_interval=bootstrap_interval,tick_interval
        self._engine=None
        self._other_engine=None
        from .poller import StallRestarts
        self.stall_restarts=StallRestarts()  # one per process, shared by its engine views (#385)
        self._idle_monotonic=float('-inf')  # when the bootstrap last had nothing to tick: not serving, or another process holds the lock (#388)
        self._engine_lock=threading.RLock()
        self._wake=threading.Event()
        self._stop=threading.Event()
        self._thread=None
        self._threads=[]
        self._reconciled=set()
        self._served_once=False
        self._runner=None
        self._last_tick_monotonic=None
        self._last_bootstrap_error=''
        self._started_monotonic=self.clock.monotonic()
        self.closed=False
        from .voice_bridge import VoiceBridgeRegistry
        self._voice_bridge=VoiceBridgeRegistry()
        self._voice_bridge_setting=''
        self.voice_bridge_id=''
        from .notifier import NotifierRegistry
        self._notifier=NotifierRegistry()
        self._notify_via_setting=''
        self.notify_via_invalid=False

    def register_voice_bridge(self):
        from .policy import Policy
        # Read only this startup setting; leave first-use policy fallback untouched.
        get_config=getattr(self.ctx,'get_config',None)
        if not callable(get_config): return
        # get_config reads the active Hermes home's config, so scope the snapshot.
        with home_scope(self.home): self._voice_bridge_setting=get_config('voice_bridge','')
        try: self.voice_bridge_id=Policy.from_settings({'voice_bridge':self._voice_bridge_setting}).voice_bridge
        except (ValueError,TypeError,OverflowError): self.voice_bridge_id=''
        emit,subscribe=getattr(self.ctx,'emit',None),getattr(self.ctx,'subscribe',None)
        if not self.voice_bridge_id or not callable(emit) or not callable(subscribe): return
        try:
            subscribe(self.voice_bridge_id+':heartbeat2_voice_bridge',self._voice_bridge.announce)
            emit('voice_bridge_wanted',{'version':1})
        except Exception:
            LOG.warning('heartbeat2 voice bridge event bus unavailable',exc_info=True)

    def register_notifier(self):
        from .policy import Policy
        get_config=getattr(self.ctx,'get_config',None)
        if not callable(get_config): return
        with home_scope(self.home): self._notify_via_setting=get_config('notify_via','')
        try: setting=Policy.from_settings({'notify_via':self._notify_via_setting}).notify_via
        except (ValueError,TypeError,OverflowError):
            self.notify_via_invalid=True
            LOG.warning('heartbeat2 notify_via ignored: expected <plugin>:<target> or blank')
            return
        emit,subscribe=getattr(self.ctx,'emit',None),getattr(self.ctx,'subscribe',None)
        if not setting or not callable(emit) or not callable(subscribe): return
        try:
            subscribe(setting.split(':',1)[0]+':heartbeat2_notifier',self._notifier.announce)
            emit('notifier_wanted',{'version':1})
        except Exception:
            LOG.warning('heartbeat2 notifier event bus unavailable',exc_info=True)

    def notifier(self):
        try: return self._notifier.get()
        except Exception: return None

    def voice_bridge(self):
        try: return self._voice_bridge.get()
        except Exception: return None

    def policy(self,store=None):
        from dataclasses import fields, replace
        from .policy import Policy
        with self._policy_lock,home_scope(self.home):
            settings={f.name:(self._notify_via_setting if f.name=='notify_via' else
                              self._voice_bridge_setting if f.name=='voice_bridge' else
                              self.ctx.get_config(f.name,getattr(Policy(),f.name)))
                      for f in fields(Policy) if f.name not in {'clock','profile_timezone','followed_timezone'}}
            profile=''
            try:
                from hermes_time import get_timezone_name
                profile=get_timezone_name()
                self.zone_read=True
            except Exception:
                self.zone_read=False
                # A failed lookup keeps the zone in use: a passing error would move every cron time away and back (#170).
                if self._last_good is not None: profile=self._last_good.profile_timezone
            errors={}
            try:
                policy=Policy.from_settings(settings,clock=self.clock,profile_timezone=profile)
            except (ValueError,TypeError,OverflowError):
                for key,value in list(settings.items()):
                    try: Policy.from_settings({key:value},clock=self.clock,profile_timezone=profile)
                    except (ValueError,TypeError,OverflowError) as exc:
                        errors[key]=str(exc)
                        if key in {'voice_bridge','notify_via'}: settings[key]=''
                        elif key=='stop_hint': settings.pop(key)
                        elif self._last_good is not None: settings[key]=getattr(self._last_good,key)
                        else: settings.pop(key)
                try: policy=Policy.from_settings(settings,clock=self.clock,profile_timezone=profile)
                except (ValueError,TypeError,OverflowError):
                    policy=self._last_good or Policy.from_settings({},clock=self.clock,profile_timezone=profile)
            engine=self._engine
            store=store or engine and engine.store
            if store is not None:
                row=store.followed_zone()
                # A CLI process, or a second app backend, reads Hermes' zone for itself but runs no wakes: it leaves what the
                # serving ones stored alone.
                state=serving.state(self.ctx._manager)
                serves=state==serving.SERVED or state==serving.BACKEND and engine is not None and not engine.other_backend_delivers()
                if row and serves and self.zone_read:
                    # As of the call, so an abbreviation that changes with the clocks (CET, CEST) stays the same zone.
                    host,name='app' if store.backend else 'gateway',policy.inherited_timezone(row['at'])[0]
                    if host not in row['inherited']:  # The other host stored it, and each reads Hermes' zone for itself.
                        store.set_followed_zone({**row,'inherited':{**row['inherited'],host:name}},instead_of=row)
                    elif name!=row['inherited'][host]:
                        LOG.info('heartbeat2 no longer follows %s: the zone it replaced has changed',row['zone'])
                        store.set_followed_zone({},instead_of=row)
                        row={}
                policy=replace(policy,followed_timezone=row.get('zone',''))
                if serves and (self.zone_read or policy.timezone or row): store.zone_in_use(policy.timezone_source()[0])
            self._last_good=policy
            self.settings_error=json.dumps([{'key':key,'reason':reason,'effective':getattr(policy,key)}
                                            for key,reason in errors.items()]) if errors else ''
            if engine is not None and engine.store.get_meta('settings_error')!=self.settings_error:
                engine.store.set_meta('settings_error',self.settings_error)
            return policy

    def _backend_engine(self):
        # A tool or command may have parked this view. Release the engine lock before reading its store.
        with self._engine_lock:
            if self.closed: return None
            return next((engine for engine in (self._engine,self._other_engine)
                         if engine is not None and engine.store.backend),None)

    def _hook_engine(self, session_id):
        if serving.state(self.ctx._manager)==serving.NO_GATEWAY:
            retained=self._backend_engine()
            if retained and (session_id in retained.intake.flights or retained.has_own_work()):
                return retained
        return self.get_engine()

    def get_engine(self):
        with self._engine_lock:
            if self.closed: raise RuntimeError('heartbeat2 runtime unloaded')
            backend=serving.state(self.ctx._manager)==serving.BACKEND
            active=self._engine
            if active is not None and active.store.backend==backend: return active
            engine=self._other_engine
            if engine is None or engine.store.backend!=backend:
                from .store import Store
                from .poller import Poller
                with home_scope(self.home):
                    store=Store(self.home/'plugin-data/heartbeat2/pulse.db',self.clock,backend=backend)
                    try:
                        engine=Poller(self.ctx,store,self.policy(store),self.clock,boot_at=self.boot_at)
                        if store.get_meta('settings_error')!=self.settings_error:
                            store.set_meta('settings_error',self.settings_error)
                    except BaseException:
                        store.close()
                        raise
                engine.refresh_policy=self.policy
                engine.restart=self.restart
                engine.stall_restarts=self.stall_restarts
                engine.signal=self._wake.set
                engine.needs_restart=self.needs_restart
                engine.runtime_status=self.status
                engine.voice_bridge=self.voice_bridge
                engine.notifier=self.notifier
                engine.notify_via_invalid=self.notify_via_invalid
            # Keep each view fixed for hooks and workers already using it.
            self._other_engine=active
            self._engine=engine
            return engine

    def inactive(self):
        """Why this runtime must not act here, or ''. A gateway that never served this home touches
        nothing for it; one that served it earlier still settles that profile's own turns. Its
        poller stays off either way."""
        if self._served_once: return ''
        here=serving.state(self.ctx._manager)
        if here in (serving.SERVED,serving.BACKEND): self._served_once=True
        return serving.REASONS[here] if here in (serving.FOREIGN,serving.UNKNOWN) else ''

    def _foreign_chat_turn(self,platform):
        """A messaging chat's turns run only in the gateway that serves this profile. A process that never
        served it and has no gateway (a script that loads the plugins and fires their hooks) must not move,
        end or wake that chat's conversation: it inherits the chat's session variables but not its turns."""
        if self._served_once or serving.state(self.ctx._manager)!=serving.NO_GATEWAY: return False
        from .policy import LOCAL_SURFACES
        from .tool import session_env
        # Check the inherited chat too: a one-shot CLI started from a chat's terminal says 'cli' but carries the chat.
        platforms={platform,session_env('HERMES_SESSION_PLATFORM')}-{''}
        return any(p not in LOCAL_SURFACES|{'cli','local','subagent'} for p in platforms)

    def _refuse_job_card(self,tool_name='',args=None,session_id='',turn_id='',**_):
        """Refuse a new or changed job in a turn HeartBeat started: its card would hold the chat for the whole approvals.timeout.

        Hermes runs this before every tool call and blocks all tools for a while if it hangs, so it only reads memory:
        no engine is opened, no lock taken, no database touched."""
        if tool_name!='cronjob_manage' or not isinstance(args,dict) or not job_cards(): return None
        if str(args.get('action') or '').strip().lower() not in ('create','update','resume'): return None
        for engine in (self._engine,self._other_engine):
            if engine is None: continue
            flight=engine.intake.flights.get(session_id)
            # A locked database can leave an ended wake's flight behind; the owner's next turn has another id.
            if flight is None or flight.turn_id and turn_id and flight.turn_id!=turn_id: continue
            # An owner who wrote into the turn is there to answer the card.
            if not flight.owner_replied: return {'action':'block','message':JOB_CHANGE_REFUSED}
        return None

    def hook(self,name,**kwargs):
        try:
            if name=='pre_tool_call': return self._refuse_job_card(**kwargs)
            if self.inactive(): return None
            if name=='pre_gateway_dispatch':
                from .grants import capture_invocation
                rewrite=capture_invocation(self.scope,kwargs.get('event'),kwargs.get('gateway'))
                if rewrite is not None:
                    try:
                        with home_scope(self.home):
                            self._hook_engine('').intake.close_private(kwargs.get('event'),kwargs.get('gateway'))
                    except Exception:  # The command's own handling must not depend on this.
                        LOG.warning('heartbeat2 could not check who wrote in a private group',exc_info=True)
                    return rewrite
            with home_scope(self.home):
                if name=='pre_llm_call':
                    if self._foreign_chat_turn(kwargs.get('platform','')): return None
                    from .intake import delegated_child
                    if not delegated_child(kwargs.get('platform','')) and (self._thread is None or not self._thread.is_alive()):
                        self.restart()
                intake=self._hook_engine(kwargs.get('session_id','')).intake
                if name=='api_request_error': return intake.api_request_error(**kwargs)
                if name in EVENTS: return intake.event(EVENTS[name],**kwargs)
                return getattr(intake,name)(**kwargs)
        except Exception:
            LOG.warning('heartbeat2 hook adapter %s failed',name,exc_info=True)
            return None

    def tool(self,args,**kwargs):
        try:
            reason=self.inactive()
            if reason: return json.dumps({'error':'engine_unavailable','reason':reason})
            with home_scope(self.home): return json.dumps(self.get_engine().tool.handle(args,**kwargs),ensure_ascii=False)
        except Exception:
            LOG.warning('heartbeat2 tool adapter failed',exc_info=True)
            return json.dumps({'error':'engine_unavailable'})

    def wake_status(self,ids):
        """For other plugins: what became of these wakes, in any chat of this profile. Reads only, and raises if it can't tell.

        An id nobody has is None. One that belongs to the profile's other host (gateway or app backend) is left out. `done` with the
        reason `message_held`: the owner hasn't been told the result yet; with `unreported`: its last turn gave no answer."""
        from datetime import datetime
        from .model import Wake
        from .policy import one_shot, owner_class
        from .poller import check_paused
        from .store import read_wake_status, _record
        ids=list(ids) if not isinstance(ids,str) else None
        if ids is None or not all(isinstance(wid,str) for wid in ids): raise TypeError('wake_status needs a list of wake ids')
        if self.closed: raise RuntimeError('heartbeat2 runtime unloaded')
        if self.inactive(): return {}
        rows=read_wake_status(self.home/'plugin-data/heartbeat2/pulse.db',ids)
        backend=serving.state(self.ctx._manager)==serving.BACKEND
        with home_scope(self.home):
            policy=self._last_good or self.policy()
            tz,stopped=policy.resolved_timezone(),check_paused()
        out=dict.fromkeys(ids)
        started={row['id'] for row in rows if row['state']=='started'}
        for row in rows:
            wid,status,reason,due=row['id'],row['status'],row['status_reason'],row['next_due_at']
            if bool(row['backend'])!=backend:
                out.pop(wid,None)
                continue
            if due is None and (key:=row['dedupe_key'] or row['paused_key'] or '').startswith('t:'):
                # Its turn is queued, held or running, or was paused before it ran: only that row still has the time.
                try: due=float(key[2:])
                except ValueError: pass
            if status=='active':
                w,now=_record(Wake,row),self.clock.now()
                # Past its expiry only a running turn, or the owner's own reminder that came due in time, still counts.
                over=(w.expires_at is not None and w.expires_at<=now and wid not in started
                      and not (owner_class(w) and one_shot(w) and due is not None and due<=w.expires_at))
                if row['state']=='pending' and row['error']: reason=row['error']
                elif due is None and row['last_error']=='stale_turn': reason='stale_turn'
                if over: status,reason='expired','expired'
                elif not policy.enabled: status,reason='paused','setting_off'
                elif row['enabled']==0: status,reason='paused','session_off'
                elif row['state'] not in {'claimed','started'} and (stopped or (row['paused_until'] or 0)>now): reason='paused_all' if stopped else 'session_paused'
            elif status=='done':
                if row['untold']: reason='message_held'
                elif row['last_outcome']=='unreported' and reason=='completed': reason='unreported'
            out[wid]={'status':status,'due':datetime.fromtimestamp(due,tz).isoformat() if due is not None else None,'reason':reason or None,
                      'running':status!='expired' and (row['state'] in {'claimed','started'} or bool((out[wid] or {}).get('running')))}
        return out

    def follow_timezone(self,zone):
        """For other plugins: the owner is in `zone` now, an IANA name they confirmed; None goes back to Hermes' zone. Never raises.

        It stays until the next call, `/pulse timezone default` or a change of Hermes' own zone. HeartBeat's `timezone` setting
        wins (`pinned`). Cron and `every … at` wakes move to their local time there, one-time reminders keep their moment.
        `ok` false: nothing was stored. The titles come from every chat of the profile: words to show, never instructions. A
        repeating one the agent created without a title has none here, also if the owner asked for it: show its time. `moved`, `wakes` (the next ten) and `one_time_waiting` (the owner's) cover only the wakes of this host
        (gateway or app backend); the profile's other host moves its own on its next tick."""
        from dataclasses import replace
        from .policy import known_zone, owner_class
        refuse=lambda error: {'ok':False,'error':error}
        try:
            if self.closed: return refuse('HeartBeat 2.0 is shut down here')
            if reason:=self.inactive(): return refuse(reason)
            if zone is not None and not known_zone(zone): return refuse('zone must be an IANA name such as Europe/Paris, or None')
            with home_scope(self.home):
                engine=self.get_engine()
                if not engine.eligible(): return refuse(serving.REASONS[serving.NO_GATEWAY])
                policy=self.policy()
                if not (self.zone_read or policy.timezone): return refuse("Hermes' time zone could not be read")
                inherited=policy.inherited_timezone()[0]
                follow='' if policy.timezone or zone==inherited else zone or ''
                wakes,now=engine.store.list_wakes(status='active'),self.clock.now()
                with self._policy_lock,engine.store.atomic():  # A refresh that read the old zone must not note it after this.
                    engine.store.set_followed_zone({'zone':follow,'inherited':{'app' if engine.store.backend else 'gateway':inherited},'at':float(now)} if follow else {})
                    # From here on it is stored, so the answer is ok. Another thread's refresh can't bring back the old zone here.
                    self._last_good=engine.policy=policy=replace(policy,followed_timezone=follow)
                    name,source=policy.timezone_source()
                    engine.store.zone_in_use(name)
                off={key for key in {w.session_key for w in wakes} if (chat:=engine.store.get_session(key)) is not None and not chat.enabled}
                moved=[] if policy.timezone else engine.move_to_zone(wakes,policy.resolved_timezone(),name)
                return {'ok':True,'zone':name,'source':source,'pinned':bool(policy.timezone),'moved':len(moved),'wakes':sorted(moved,key=lambda w:w['next'])[:10],
                        'one_time_waiting':sum(w.kind=='at' and owner_class(w) and (w.next_due_at or 0)>now and w.session_key not in off for w in wakes)}
        except Exception:
            LOG.warning('heartbeat2 could not follow the time zone',exc_info=True)
            return refuse('engine_unavailable')

    def command(self,raw_args,*,source=None):
        from .grants import PRIVATE_ACTIONS, PRIVATE_LOCAL_UNSUPPORTED, requested_action
        action=requested_action(raw_args)
        if action in PRIVATE_ACTIONS:
            from .commands import local_private_command
            if local_private_command(): return PRIVATE_LOCAL_UNSUPPORTED
        if action: return self._grant_command(raw_args,action,source)
        return self._command(raw_args)

    async def _grant_command(self, raw_args, action, source):
        # Hermes awaits a handler's coroutine on the dispatch task on all pins.
        # Consume the ingress proof there before moving SQLite work off-loop.
        import asyncio
        from .grants import command_words, take_invocation
        proof=take_invocation(self.scope,raw_args)
        return await asyncio.to_thread(self._command,command_words(action),proof=proof,source=source)

    def _command(self,raw_args,*,proof=None,source=None):
        reason=self.inactive()
        if reason: return f'HeartBeat 2.0 is inactive here: {reason}.'
        with home_scope(self.home):
            from .commands import handle
            return handle(raw_args,self,proof=proof,source=source)

    def start(self):
        with self._engine_lock:
            if self.closed or self._thread and self._thread.is_alive(): return
            stop=threading.Event()
            self._stop=stop
            self._thread=threading.Thread(target=self._bootstrap,args=(stop,),name='heartbeat2-bootstrap',daemon=True)
            self._threads.append(self._thread)
            self._started_monotonic=self.clock.monotonic()
            self._thread.start()

    def needs_restart(self):
        if self.closed: return False
        if self._thread is None or not self._thread.is_alive(): return True
        last=self._last_tick_monotonic if self._last_tick_monotonic is not None else self._started_monotonic
        # Time spent idle is not a stall. The bootstrap renews the mark every pass, so one stuck while idle still shows.
        return self.clock.monotonic()-max(last,self._idle_monotonic)>180

    def status(self):
        if self._last_bootstrap_error: return {'state':'not running','reason':self._last_bootstrap_error}
        if self._thread is None or not self._thread.is_alive(): return {'state':'not running','reason':'bootstrap thread stopped'}
        here=serving.state(self.ctx._manager)
        if here in (serving.FOREIGN,serving.UNKNOWN): return {'state':'not running','reason':serving.REASONS[here]}
        if self._runner is None or self._runner._lock_file is None:
            if (here==serving.BACKEND and self._runner and self._last_tick_monotonic is not None
                    and self._runner.other_backend_delivers()):
                return {'state':'alive','reason':'scheduler lock held elsewhere'}
            return {'state':'not running','reason':'lock held elsewhere' if self._runner else 'bootstrap starting'}
        return None

    def restart(self):
        # Cooperative replacement: old thread retains its own lock until it
        # exits; the successor cannot claim while that lock is held.
        with self._engine_lock:
            if self.closed: return
            self._stop.set()
            self._wake.set()
            self._thread=None
            self.start()

    def _bootstrap(self,stop):
        runner=None
        next_tick=self.clock.monotonic()
        try:
            with home_scope(self.home):
                while not stop.is_set():
                    # Hermes stamps its injector on managers it does not serve; ask every step.
                    here=serving.state(self.ctx._manager)
                    if here not in (serving.SERVED,serving.BACKEND):
                        self._idle_monotonic=self.clock.monotonic()
                        if runner: runner.release()
                        if here==serving.NO_GATEWAY and self.clock.monotonic()>=next_tick:
                            retained=self._backend_engine()
                            if retained and retained.has_own_work():
                                # The injector is gone. Settle only our claims; leave dispatch to a serving process.
                                with retained.store.atomic(): retained.acks(own_only=True)
                                next_tick=self.clock.monotonic()+self.tick_interval
                        stop.wait(self.bootstrap_interval)
                        continue
                    self._served_once=True
                    e=self.get_engine()
                    if runner is None or runner.store is not e.store:
                        if runner: runner.close()
                        from .poller import Poller
                        runner=Poller(self.ctx,e.store,e.policy,self.clock,boot_at=self.boot_at)
                        runner.voice_bridge=self.voice_bridge
                        runner.notifier=self.notifier
                        runner.notifications=e.notifications
                        runner._owns_notifications=False
                        runner.notify_via_invalid=self.notify_via_invalid
                        runner.refresh_policy=self.policy
                        # The runner shares the store; the hook engine owns the bindings and flights.
                        runner.fold_split_chats=e.fold_split_chats
                        runner.chat_key=e.chat_key
                        runner.hook_flights=lambda e=e: e.intake.flights
                        runner.process_start=runner.store.backend not in self._reconciled
                        self._runner=runner
                    if not runner.store.backend and not runner.acquire():
                        # A lock held in this process is our own stuck tick's: that wait is a real stall.
                        if not runner.lock_held_here(): self._idle_monotonic=self.clock.monotonic()
                        stop.wait(self.bootstrap_interval*15)
                        continue
                    if not runner.store.backend: self._reconciled.add(False)
                    remaining=next_tick-self.clock.monotonic()
                    if remaining>0:
                        self._wake.wait(min(remaining,self.bootstrap_interval))
                        self._wake.clear()
                        continue
                    runner.tick()
                    if runner.store.backend and runner._lock_file is not None: self._reconciled.add(True)
                    # An app backend also ticks without the lock. If a replaced poller of this process holds it, that one
                    # is stuck: the scheduler isn't running, so this pass must not hide the stall (#388). A backend's
                    # epoch doesn't carry this process's nonce, so the lock record alone decides, without a database read.
                    if runner._lock_file is not None or runner._lock_path() not in serving.held_locks():
                        self._last_tick_monotonic=self.clock.monotonic()
                    self._last_bootstrap_error=''
                    next_tick=self.clock.monotonic()+self.tick_interval
        except Exception as exc:
            self._last_bootstrap_error=type(exc).__name__
            if self._engine:
                self._engine.store.set_meta('last_error',self._last_bootstrap_error)
            LOG.warning('heartbeat2 bootstrap stopped',exc_info=True)
        finally:
            if runner: runner.close()

    def close(self):
        with self._engine_lock:
            if self.closed: return
            self.closed=True
            self._stop.set()
            self._wake.set()
            engines=tuple(engine for engine in (self._engine,self._other_engine) if engine is not None)
            for engine in engines: engine.notifications.stop()
        self._voice_bridge.close()
        self._notifier.close()
        # No engine, store or global registration lock is held while joining.
        for engine in engines: engine.notifications.close()
        for thread in self._threads:
            if thread is not threading.current_thread(): thread.join(timeout=.5)
        for engine in engines:
            from .poller import LOCAL_EPOCHS
            LOCAL_EPOCHS.discard(engine.epoch)
            worker=engine.notifications.thread
            threads=self._threads+([worker] if worker is not None else [])
            # A live tick or transport still owns this connection.
            if all(not t.is_alive() for t in threads):
                engine.close()
                engine.store.close()
        with _GUARD:
            if _RUNTIMES.get(self.scope) is self: _RUNTIMES.pop(self.scope,None)


def _register_surfaces(ctx,runtime):
    from .tool import SCHEMA,DESCRIPTION
    # RecordingContext audits registration without ever invoking these adapters.
    def tool(args,**kwargs):
        return runtime.tool(args,**kwargs) if runtime else json.dumps({'error':'engine_unavailable'})
    # Reached by other plugins of the profile: registry.get_entry('pulse').handler.wake_status(ids)
    tool.wake_status=lambda ids: runtime.wake_status(ids) if runtime else {}
    tool.follow_timezone=lambda zone: runtime.follow_timezone(zone) if runtime else {'ok':False,'error':'engine_unavailable'}
    ctx.register_tool(name='pulse',toolset='heartbeat2',schema=SCHEMA,handler=tool,description=DESCRIPTION)
    for name in HOOKS:
        # Hermes blocks a tool when this hook is slow, so a version without the card doesn't get it at all.
        if name=='pre_tool_call' and not job_cards(): continue
        def callback(_name=name,**kwargs):
            return runtime.hook(_name,**kwargs) if runtime else None
        ctx.register_hook(name,callback)
    def command(args, *, source=None):
        return runtime.command(args,source=source) if runtime else 'Error: no profile runtime.'
    # Hermes 1.0.2 and later run it while a turn runs, if asked. Older ones don't know the keyword.
    try: mid_turn={'busy_policy':'dispatch'} if 'busy_policy' in inspect.signature(ctx.register_command).parameters else {}
    except (TypeError,ValueError): mid_turn={}
    ctx.register_command(name='pulse',handler=command,
                         description='HeartBeat 2.0 wakes and watchers',args_hint='<action>',**mid_turn)
    skill=getattr(ctx,'register_skill',None)
    if skill:
        skill('heartbeat2-usage',Path(__file__).resolve().parents[1]/'skills/heartbeat2-usage/SKILL.md',
              'Your own time in this chat: roles you own, follow-ups, watchers and own-time turns, within the owner\'s budgets.')
        skill('heartbeat2-report-problem',Path(__file__).resolve().parents[1]/'skills/heartbeat2-report-problem/SKILL.md',
              'HeartBeat 2.0: report a bug or problem')


def register(ctx,**options):
    # Capability recording is import-light and does not create a runtime/thread.
    if not callable(getattr(ctx,'register_tool',None)): return None
    manager=getattr(ctx,'_manager',None)
    if manager is None or not getattr(manager,'home_path',None) or not getattr(manager,'scope_key',None):
        _register_surfaces(ctx,None)
        return None
    scope=manager.scope_key
    load_all()
    with _GUARD:
        runtime=_RUNTIMES.get(scope)
        if runtime is not None and not runtime.closed: return runtime
        runtime=Runtime(ctx,**options)
        _RUNTIMES[scope]=runtime
        try:
            _register_surfaces(ctx,runtime)
            cleanup=getattr(ctx,'on_unload',None)
            if cleanup: cleanup(runtime.close)
            runtime.register_voice_bridge()
            runtime.register_notifier()
            runtime.start()
            return runtime
        except BaseException:
            runtime.close()
            raise
