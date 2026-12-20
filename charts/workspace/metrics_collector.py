"""MetricsCollector, ProductMetricsCollector, and PrometheusMetricsCollector:
workspace resource, product, and Prometheus exposition collectors, moved out of
server.py.
"""
from observability_logging import legacy_log
import os
import sys
import time

import poll_cache
import task_status
import upload_storage
from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('ALERT_THRESHOLDS', 'BoardMetricsManager', 'BrowserHandler',
                'EmbeddingWorker', 'HypervisorSession', 'MemoryManager',
                'ProcessCounters', 'ProjectsManager', 'REGISTRY',
                '_BOARDS_AVAILABLE', '_TASK_OUTCOME_AVAILABLE',
                '_TOKEN_PRICING_AVAILABLE', '_TOKEN_USAGE_AVAILABLE',
                'boards', 'prom', 'to', 'tp', 'tu')

ALERT_THRESHOLDS = BoardMetricsManager = BrowserHandler = None
EmbeddingWorker = HypervisorSession = MemoryManager = None
ProcessCounters = ProjectsManager = REGISTRY = None
boards = prom = to = tp = tu = None
_BOARDS_AVAILABLE = _TASK_OUTCOME_AVAILABLE = False
_TOKEN_PRICING_AVAILABLE = _TOKEN_USAGE_AVAILABLE = False
_server = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    global _server
    _server = module
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


def _srv(name):
    if _server is not None:
        return getattr(_server, name)
    return globals()[name]


class MetricsCollector:
    """Collects system metrics from /proc filesystem and os.statvfs"""

    # CPU % as the delta since the last poll, no 500 ms sleep per request.
    _cpu = poll_cache.CpuSampler(lambda: poll_cache.read_proc_cpu_times())

    @staticmethod
    def get_cpu_usage():
        """Get CPU usage percentage using /proc/stat"""
        try:
            usage_percent = MetricsCollector._cpu.percent()

            # Count CPU cores
            cores = 0
            with open('/proc/stat', 'r') as f:
                for line in f:
                    if line.startswith('cpu') and line[3].isdigit():
                        cores += 1

            return {
                'usage_percent': round(usage_percent, 1),
                'cores': cores if cores > 0 else 1
            }
        except Exception as e:
            return {'usage_percent': 0.0, 'cores': 1, 'error': str(e)}

    @staticmethod
    def get_memory_usage():
        """Get memory usage from /proc/meminfo"""
        try:
            meminfo = {}
            with open('/proc/meminfo', 'r') as f:
                for line in f:
                    parts = line.split()
                    key = parts[0].rstrip(':')
                    value = int(parts[1])  # Value in kB
                    meminfo[key] = value

            total_kb = meminfo.get('MemTotal', 0)
            available_kb = meminfo.get('MemAvailable', meminfo.get('MemFree', 0))
            used_kb = total_kb - available_kb

            total_mb = total_kb / 1024
            used_mb = used_kb / 1024
            available_mb = available_kb / 1024

            percent = (used_kb / total_kb * 100) if total_kb > 0 else 0

            return {
                'total_mb': round(total_mb, 1),
                'used_mb': round(used_mb, 1),
                'available_mb': round(available_mb, 1),
                'percent': round(percent, 1)
            }
        except Exception as e:
            return {'total_mb': 0, 'used_mb': 0, 'available_mb': 0, 'percent': 0, 'error': str(e)}

    @staticmethod
    def get_disk_usage():
        """Get disk usage for /home/dev"""
        try:
            path = '/home/dev'
            if not os.path.exists(path):
                path = '/'

            stat = os.statvfs(path)
            total_bytes = stat.f_blocks * stat.f_frsize
            available_bytes = stat.f_bavail * stat.f_frsize
            used_bytes = total_bytes - available_bytes

            total_gb = total_bytes / (1024 ** 3)
            used_gb = used_bytes / (1024 ** 3)
            available_gb = available_bytes / (1024 ** 3)

            percent = (used_bytes / total_bytes * 100) if total_bytes > 0 else 0

            return {
                'total_gb': round(total_gb, 1),
                'used_gb': round(used_gb, 1),
                'available_gb': round(available_gb, 1),
                'percent': round(percent, 1),
                'path': path
            }
        except Exception as e:
            return {'total_gb': 0, 'used_gb': 0, 'available_gb': 0, 'percent': 0, 'path': '/home/dev', 'error': str(e)}

    @staticmethod
    def get_upload_usage():
        """Managed upload storage against its cap (#556). Reads the handler's
        attributes at call time so a pinned test root is honoured here too."""
        try:
            return upload_storage.usage(BrowserHandler.HOME_DEV,
                                        BrowserHandler.UPLOAD_QUOTA_BYTES)
        except Exception as e:
            return {'used_bytes': 0, 'quota_bytes': BrowserHandler.UPLOAD_QUOTA_BYTES,
                    'available_bytes': None, 'percent': 0, 'error': str(e)}

    @staticmethod
    def get_alerts(cpu, memory, disk, uploads=None):
        """Generate alerts based on current metrics"""
        alerts = []

        if cpu.get('usage_percent', 0) >= ALERT_THRESHOLDS['cpu']['critical']:
            alerts.append({'type': 'critical', 'resource': 'cpu', 'message': f"CPU usage at {cpu['usage_percent']}%"})
        elif cpu.get('usage_percent', 0) >= ALERT_THRESHOLDS['cpu']['warning']:
            alerts.append({'type': 'warning', 'resource': 'cpu', 'message': f"CPU usage at {cpu['usage_percent']}%"})

        if memory.get('percent', 0) >= ALERT_THRESHOLDS['memory']['critical']:
            alerts.append({'type': 'critical', 'resource': 'memory', 'message': f"Memory usage at {memory['percent']}%"})
        elif memory.get('percent', 0) >= ALERT_THRESHOLDS['memory']['warning']:
            alerts.append({'type': 'warning', 'resource': 'memory', 'message': f"Memory usage at {memory['percent']}%"})

        if disk.get('percent', 0) >= ALERT_THRESHOLDS['disk']['critical']:
            alerts.append({'type': 'critical', 'resource': 'disk', 'message': f"Disk usage at {disk['percent']}%"})
        elif disk.get('percent', 0) >= ALERT_THRESHOLDS['disk']['warning']:
            alerts.append({'type': 'warning', 'resource': 'disk', 'message': f"Disk usage at {disk['percent']}%"})

        # Only with a cap set: unbounded storage has no percentage to alarm on.
        if uploads and uploads.get('quota_bytes'):
            pct = uploads.get('percent', 0)
            level = ('critical' if pct >= ALERT_THRESHOLDS['uploads']['critical']
                     else 'warning' if pct >= ALERT_THRESHOLDS['uploads']['warning']
                     else None)
            if level:
                cap = upload_storage.human_bytes(uploads['quota_bytes'])
                alerts.append({'type': level, 'resource': 'uploads',
                               'message': f'Upload storage at {pct}% of the {cap} limit'})

        return alerts

    @staticmethod
    def get_all_metrics():
        """Return all metrics as a dictionary"""
        cpu = MetricsCollector.get_cpu_usage()
        memory = MetricsCollector.get_memory_usage()
        disk = MetricsCollector.get_disk_usage()
        uploads = MetricsCollector.get_upload_usage()
        alerts = MetricsCollector.get_alerts(cpu, memory, disk, uploads)
        # cpu/mem/disk never wait on the product scan: stale while refreshing, or 'pending' (None) when cold.
        product, product_state = ProductMetricsCollector._poll_cache.get_stale_while_revalidate(
            ProductMetricsCollector.get_product_metrics,
            wait=poll_cache.env_seconds('KC_PRODUCT_METRICS_WAIT', 1.5))

        return {
            'cpu': cpu,
            'memory': memory,
            'disk': disk,
            # Managed uploads and their cap (#556): the slice of the volume
            # uploads may occupy, where 'disk' is the whole PVC.
            'uploads': uploads,
            'alerts': alerts,
            'timestamp': time.time(),
            # Product-usage metrics (#363) — a SEPARATE section from the system
            # cpu/memory/disk above. NB: this 'product.memory' is the knowledge
            # store's recall counts, NOT RAM (which is the top-level 'memory').
            'product': product,
            'product_state': product_state,  # 'fresh' | 'stale' (refreshing) | 'pending'
        }


class ProductMetricsCollector:
    """Product-usage metrics (#363): chat counts, token usage, skill
    invocations, and memory-store recall counts — how the product is *used*,
    as opposed to MetricsCollector's system health (CPU/RAM/disk).

    Deliberately a separate collector/section so 'memory' (the knowledge store)
    is never conflated with 'memory' (RAM). Every source is optional and
    failure-isolated: a missing subsystem or a read error degrades that one
    section to zeros/empty rather than failing the whole /metrics response."""

    RECALL_TOP_N = 10
    # The /metrics poll re-read ~600 task/thread files per call; reuse for 5 s.
    _poll_cache = poll_cache.StampedCache('KC_PRODUCT_METRICS_TTL', 5)

    @staticmethod
    def _with_build_tokens(tokens, task_metas=None):
        """Fold Build spend into the product token block (#574).

        Additive by design: every pre-#574 key keeps its exact meaning and its
        thread-only scope, and the new figures sit alongside under `threads` /
        `builds` / `all` — so no reader of `tokens.total` silently starts seeing
        a different number under the same name.

        `task_metas` is an already-scanned task.json list; passing it lets a
        caller that needs the metas for its own reasons (the Prometheus
        exposition, #105) share one walk of the tasks directory instead of
        provoking a second. `None` means "scan", i.e. exactly the old
        behaviour."""
        threads = tokens.get('threads')
        if not isinstance(threads, dict):
            # An older/absent hypervisor: no thread figures, but Builds still
            # count — and the shape must stay uniform for its readers.
            threads = tu.public_block(None, sessions=0)
        thread_cov = tokens.get('coverage') or tu.coverage_summary()
        builds, build_cov = ClaudeTaskManager.build_token_totals(task_metas)
        combined = tu.empty_usage()
        tu.add_usage(combined, threads)
        tu.add_usage(combined, builds)
        all_block = tu.public_block(combined,
                                    sessions=threads.get('sessions', 0),
                                    tasks=builds.get('tasks', 0))
        out = {
            **tokens,
            'schema': tu.SCHEMA_VERSION,
            'threads': threads,
            'builds': builds,
            'all': all_block,
            'coverage': {
                'measured_assistants': sorted(tu.INSTRUMENTED_ASSISTANTS),
                'thread_measured_assistants': sorted(tu.THREAD_INSTRUMENTED_ASSISTANTS),
                'threads': thread_cov,
                'builds': build_cov,
            },
        }
        # Phase 2 (#573): workspace-plane estimated cost using the chart-values
        # model → price table. Additive and failure-isolated.
        if _srv('_TOKEN_PRICING_AVAILABLE'):
            try:
                out['cost'] = tp.price_product_tokens(threads, builds, all_block)
            except Exception as e:
                out['cost_error'] = str(e)
        return out

    @staticmethod
    def get_product_metrics(task_metas=None):
        # chats / tokens / skills are aggregated from the hypervisor thread
        # metadata (cheap thread.json reads); memory recalls come from the
        # memory store's maintained access counters.
        chats = {'total': 0, 'active': 0}
        tokens = {'total': 0, 'input': 0, 'output': 0, 'per_session_avg': 0}
        skills = {'invocations_by_name': {}}
        hv_session = _srv('HypervisorSession')
        if hv_session is not None:
            try:
                totals = hv_session.product_totals()
                chats = totals.get('chats', chats)
                tokens = totals.get('tokens', tokens)
                skills = totals.get('skills', skills)
            except Exception as e:  # never let one section 500 the endpoint
                chats = {**chats, 'error': str(e)}
        # Builds (#574). `total` / `input` / `output` / `per_session_avg` above
        # keep their pre-#574 meanings — Hypervisor threads only — because
        # existing readers depend on them. The complete, class-separated picture
        # lands beside them: `threads`, `builds`, and `all` (threads + builds,
        # the figure that finally includes the workspace's biggest spenders),
        # each with the four priceable classes apart and a per-model breakdown.
        if _srv('_TOKEN_USAGE_AVAILABLE'):
            try:
                tokens = ProductMetricsCollector._with_build_tokens(tokens, task_metas)
            except Exception as e:
                tokens = {**tokens, 'error': str(e)}
        memory = {'recall_count_by_key': []}
        mem_mgr = _srv('MemoryManager')
        if mem_mgr is not None:
            try:
                memory = {'recall_count_by_key': mem_mgr.recall_counts(
                    limit=ProductMetricsCollector.RECALL_TOP_N)}
            except Exception as e:
                memory = {'recall_count_by_key': [], 'error': str(e)}
        return {
            'chats': chats,
            'tokens': tokens,
            'skills': skills,
            'memory': memory,
        }


class PrometheusMetricsCollector:
    """The platform's own metrics, in Prometheus text exposition format (#105).

    Served at **/metrics/prometheus**, deliberately NOT by content-negotiating
    the existing JSON `/metrics`. The dashboard SPA polls that endpoint and one
    misread `Accept` header would blank the Metrics page silently; sharing a URL
    between two representations also needs `Vary: Accept` to survive the ingress
    and oauth2-proxy in front of this server, and getting that wrong caches one
    consumer's body for the other. A distinct path has no cache key to get
    wrong, and `metrics_path` is a one-line field in any scrape config.

    ── COUNTER vs GAUGE ──────────────────────────────────────────────────────
    Only `ProcessCounters`-backed figures are counters. Everything else here is
    derived from task.json / thread.json / SQLite and *falls* when a task,
    thread or memory is deleted, so it is a gauge — see ProcessCounters for why
    typing those as counters would manufacture spikes.

    ── CARDINALITY ───────────────────────────────────────────────────────────
    Every label here is drawn from a fixed, small vocabulary: scope (2), token
    class (4), coverage (3), task status (7), hook outcome (2), section (6).
    The one label with values from data rather than code is `model`, and it is
    capped at MAX_MODELS with the tail folded into `model="other"`. Nothing is
    ever labelled by task id, thread id, session id, workdir, project or URL:
    each distinct value of those is a permanent time series, and that is the
    standard way to take a Prometheus down.

    ── SCRAPE COST ───────────────────────────────────────────────────────────
    One `os.listdir` + one `json.load` per task.json, one `read_meta()` per
    hypervisor thread, and one indexed `COUNT(*)` on the embedding queue. That
    is the same work the JSON `/metrics` already does on every dashboard poll,
    as is the walk of the managed upload dirs, and the task scan is shared between the token and task sections rather than
    run twice. Deliberately excluded: CPU utilisation (`get_cpu_usage` diffs
    /proc/stat against the last poll, or sleeps 100 ms for one) and RAM/disk
    (kubelet and cAdvisor already export both, per container and per PVC).
    Also excluded: memory recall counts and skill invocations, whose natural
    label is a key/skill name — unbounded.
    """

    PREFIX = 'kubecoder_'

    #: Terminal + live statuses ClaudeTaskManager writes. Anything else is
    #: folded into `unknown` so a stray value can't mint a new series.
    TASK_STATUSES = task_status.ALL_STATUSES
    UNKNOWN_STATUS = 'unknown'

    #: Where agent spend happened. Summing over this gives the workspace total;
    #: `all` is deliberately NOT exposed, because a consumer summing scopes and
    #: then adding `all` would double-count.
    SCOPES = ('threads', 'builds')

    HOOK_OUTCOMES = ('delivered', 'failed')
    HOOK_COUNTER = 'hook_deliveries'

    #: Distinct `model` label values kept per scope before the tail is folded
    #: into `other`. Model ids come out of a transcript we do not control, so
    #: the cap is what makes this label bounded rather than merely small.
    MAX_MODELS = 20
    MODEL_UNKNOWN = 'unknown'
    MODEL_OTHER = 'other'
    #: Tokens a ledger counted but attributed to no model. Emitted always, even
    #: at zero, so `sum by (class) (kubecoder_agent_tokens)` is exactly the
    #: ledger's own class total rather than "whatever the breakdown happened to
    #: cover".
    MODEL_UNATTRIBUTED = 'unattributed'

    SECTIONS = ('tokens', 'tasks', 'hooks', 'memory', 'boards', 'uploads')

    #: Distinct `board` label values before the tail is folded into `other`.
    #: Board ids are operator-created, so they are small in practice but
    #: unbounded in principle — and an unbounded label is the standard way to
    #: take a Prometheus down.
    MAX_BOARDS = 20
    BOARD_OTHER = 'other'

    @staticmethod
    def _int(value):
        """Any value → a non-negative int. The ledgers are already sanitized;
        this is for the degraded shapes (`{'error': ...}`) the JSON collector
        substitutes when a subsystem is broken."""
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _task_metas():
        """Every task.json, or `[]`. Never raises — one unreadable tasks dir
        must not cost the scrape its other sections."""
        try:
            return _srv('ProjectsManager')._scan_task_metas()
        except Exception as e:
            legacy_log('workspace', f'[prom-metrics] task scan failed: {e}', file=sys.stderr)
            return []

    @classmethod
    def render(cls):
        """The whole exposition as text. Each section is isolated: a failure
        drops that section's families and reports itself through
        `kubecoder_metrics_collector_up`, so a zero is never mistaken for a
        measurement."""
        exp = prom.Exposition()
        metas = cls._task_metas()
        up = {}
        for section in cls.SECTIONS:
            fn = getattr(cls, '_add_' + section)
            try:
                up[section] = 1 if fn(exp, metas) else 0
            except Exception as e:
                up[section] = 0
                legacy_log('workspace', f'[prom-metrics] section {section} failed: '
                      f'{type(e).__name__}: {e}', file=sys.stderr)
        exp.gauge(
            cls.PREFIX + 'metrics_collector_up',
            '1 when this section of the exposition was collected successfully, '
            '0 when its source was unavailable or errored — a 0 here means the '
            "section's other metrics are missing, not that they are zero.",
            [({'section': s}, up.get(s, 0)) for s in cls.SECTIONS])
        return exp.render()

    @classmethod
    def scrape(cls):
        """What a scrape receives: the product exposition above, then this
        process's HTTP telemetry (observability_metrics.REGISTRY, #869).

        Kept out of render() on purpose. render() is the product vocabulary
        pinned by prometheus_metrics_test.CardinalityTests (a fixed label set,
        well under 100 series); the HTTP families are histograms by route,
        bounded by the RouteTable rather than by that budget, and have their
        own cardinality tests (HttpTelemetryCardinalityTests)."""
        return cls.render() + REGISTRY.exposition()

    # ── tokens (#574 classes, the figures #581 is blocked on) ─────────────

    @classmethod
    def _model_samples(cls, scope, block):
        """`[(labels, value)]` for one scope's per-model token breakdown.

        Two properties this has to hold, both of which are the point:

        * the sum over `model` equals the ledger's own top-level class total.
          The breakdown is reconciled against it and any difference is emitted
          as `model="unattributed"` rather than silently dropped, so a partial
          `by_model` under-reports nothing.
        * the number of `model` values is bounded. The tail beyond MAX_MODELS
          (ranked by tokens, so the cap sheds the least interesting) is folded
          into `other`, which keeps the sum property above intact.
        """
        by_model = block.get('by_model')
        per_model = {}
        for raw, entry in (by_model if isinstance(by_model, dict) else {}).items():
            if not isinstance(entry, dict):
                continue
            name = str(raw).strip() or cls.MODEL_UNKNOWN
            tgt = per_model.setdefault(name, {c: 0 for c in tu.CLASSES})
            for c in tu.CLASSES:
                tgt[c] += cls._int(entry.get(c))

        ranked = sorted(per_model.items(),
                        key=lambda kv: (-sum(kv[1].values()), kv[0]))
        kept = {name: dict(counts) for name, counts in ranked[:cls.MAX_MODELS]}
        for _, counts in ranked[cls.MAX_MODELS:]:
            tail = kept.setdefault(cls.MODEL_OTHER, {c: 0 for c in tu.CLASSES})
            for c in tu.CLASSES:
                tail[c] += counts[c]

        attributed = {c: sum(v[c] for v in per_model.values()) for c in tu.CLASSES}
        # setdefault + add, not assignment: a model genuinely called
        # "unattributed" must be merged with the residual rather than replaced
        # by it, or the sum-equals-total property quietly breaks.
        residual = kept.setdefault(cls.MODEL_UNATTRIBUTED,
                                   {c: 0 for c in tu.CLASSES})
        for c in tu.CLASSES:
            # clamp: a breakdown that somehow exceeds its own total must not
            # emit a negative token count.
            residual[c] += max(0, cls._int(block.get(c)) - attributed[c])
        return [({'scope': scope, 'model': name, 'class': c}, counts[c])
                for name, counts in kept.items() for c in tu.CLASSES]

    @classmethod
    def _add_tokens(cls, exp, metas):
        if not _srv('_TOKEN_USAGE_AVAILABLE'):
            return False
        product = ProductMetricsCollector.get_product_metrics(task_metas=metas)
        tokens = product.get('tokens') if isinstance(product, dict) else {}
        tokens = tokens if isinstance(tokens, dict) else {}

        samples, residue = [], []
        for scope in cls.SCOPES:
            block = tokens.get(scope)
            block = block if isinstance(block, dict) else {}
            samples.extend(cls._model_samples(scope, block))
            residue.append(({'scope': scope},
                            cls._int(block.get('legacy_input_combined'))))

        exp.gauge(
            cls.PREFIX + 'agent_tokens',
            'Agent tokens recorded by the ledgers currently on disk, split by '
            'the four priceable classes (#574). A GAUGE, not a counter: '
            'deleting a task or thread removes its ledger and this figure '
            'falls, which a counter would report as a reset and re-credit as '
            'a spike.',
            samples)
        exp.gauge(
            cls.PREFIX + 'agent_tokens_unclassified',
            'Tokens from pre-#574 ledgers whose input classes were summed '
            'before being recorded and cannot be split apart again. Counted '
            'but never priceable — kept out of kubecoder_agent_tokens so that '
            'summing that metric can never over-price a cache read as fresh '
            'input.',
            residue)

        coverage = tokens.get('coverage')
        coverage = coverage if isinstance(coverage, dict) else {}
        runs = []
        for scope in cls.SCOPES:
            block = coverage.get(scope)
            block = block if isinstance(block, dict) else {}
            for state in (tu.COVERAGE_MEASURED, tu.COVERAGE_NOT_INSTRUMENTED,
                          tu.COVERAGE_NO_SESSION):
                runs.append(({'scope': scope, 'coverage': state},
                             cls._int(block.get(state))))
        exp.gauge(
            cls.PREFIX + 'agent_runs',
            'Agent runs (hypervisor threads / Build tasks) by how measurable '
            'their token spend is. THE ZERO-DISAMBIGUATOR: only '
            'coverage="measured" runs can report spend at all, so a fleet '
            'total is only as complete as this metric says it is — an '
            'uninstrumented assistant contributes a 0 that means "unknown", '
            'not "spent nothing".',
            runs)
        return True

    # ── tasks ─────────────────────────────────────────────────────────────

    @classmethod
    def _add_tasks(cls, exp, metas):
        counts = {s: 0 for s in cls.TASK_STATUSES + (cls.UNKNOWN_STATUS,)}
        for m in metas:
            status = m.get('status') if isinstance(m, dict) else None
            counts[status if status in counts else cls.UNKNOWN_STATUS] += 1
        exp.gauge(
            cls.PREFIX + 'tasks',
            'Tasks on this workspace by status. Status is read straight from '
            'task.json; the background reconciler keeps it ~10s fresh, so this '
            'costs no tmux calls. Statuses outside the known set fold into '
            '"unknown" rather than minting a series.',
            [({'status': s}, n) for s, n in counts.items()])
        if _srv('_TASK_OUTCOME_AVAILABLE'):
            outcomes, failures = to.outcome_metrics(metas)
            exp.gauge(
                cls.PREFIX + 'task_outcomes',
                'Build tasks by deterministic verification outcome label (#951).',
                [({'label': k}, n) for k, n in outcomes.items()])
            exp.gauge(
                cls.PREFIX + 'task_failures',
                'Failed Build tasks by classified failure cause (#951).',
                [({'class': k}, n) for k, n in failures.items()])
        import task_interventions as _ti
        _ti.add_prometheus_metrics(exp, metas, tasks_dir=ClaudeTaskManager.TASKS_DIR, prefix=cls.PREFIX)
        return True

    # ── completion hooks ──────────────────────────────────────────────────

    @classmethod
    def _add_hooks(cls, exp, metas):
        snapshot = ProcessCounters.get(cls.HOOK_COUNTER)
        exp.counter(
            cls.PREFIX + 'hook_deliveries_total',
            'Completion hooks that reached a terminal outcome since this '
            'process started — delivered, or failed after exhausting retries. '
            'One increment per hook, not per attempt, so a flaky endpoint does '
            'not inflate the failure rate. A genuine counter: incremented in '
            'process as the event happens, so it only resets on restart, which '
            'Prometheus models.',
            [({'outcome': outcome},
              snapshot.get((('outcome', outcome),), 0))
             for outcome in cls.HOOK_OUTCOMES])

        dead = 0
        for m in metas:
            delivery = m.get('hook_delivery') if isinstance(m, dict) else None
            if isinstance(delivery, dict) and delivery.get('state') == 'failed':
                dead += 1
        exp.gauge(
            cls.PREFIX + 'hook_dead_letters',
            'Tasks whose completion hook exhausted its retries and is waiting '
            'to be redelivered. A gauge read from task.json, so unlike the '
            'counter above it survives a restart — and it falls when a hook is '
            'redelivered or its task is pruned, which is exactly why it is not '
            'a counter.',
            [({}, dead)])
        return True

    # ── memory subsystem ──────────────────────────────────────────────────

    @classmethod
    def _add_memory(cls, exp, metas):
        mem_mgr = _srv('MemoryManager')
        if mem_mgr is None:
            return False
        exp.gauge(
            cls.PREFIX + 'memory_embeddings_pending',
            'Memories written but not yet vectorised. One indexed COUNT(*) on '
            'a table #597 bounds at one row per memory.',
            [({}, mem_mgr.pending_embeddings())])
        running = False
        emb_worker = _srv('EmbeddingWorker')
        if emb_worker is not None:
            try:
                running = bool((emb_worker.status() or {}).get('running'))
            except Exception:
                running = False
        exp.gauge(
            cls.PREFIX + 'memory_embeddings_worker_up',
            '1 when the embedding worker thread is alive. Without it the queue '
            'depth above is unactionable: a queue that only grows is normal on '
            'a workspace with no embedding provider configured, and a problem '
            'on one that has.',
            [({}, 1 if running else 0)])
        return True

    # ── boards (#588 Phase 7) ─────────────────────────────────────────────

    @classmethod
    def _add_boards(cls, exp, metas):
        """Approval rate and disposition distribution, per board.

        Read from the decision LEDGER rather than the review queue, because the
        queue overwrites: a decided record is replaced when the item is staged
        again, which the re-scoping round trip makes routine.

        `board` is the first label in this collector drawn from operator data
        rather than a fixed vocabulary, so it is capped exactly as `model` is —
        the class docstring commits to every label being bounded and this is
        not the place to make an exception.
        """
        if not _srv('_BOARDS_AVAILABLE'):
            return False
        bm = _srv('BoardMetricsManager')
        board_ids = bm.board_ids()
        stats = []
        for board_id in board_ids:
            try:
                stats.append(bm.for_board(board_id))
            except Exception as e:
                legacy_log('workspace', f'[prom-metrics] board {board_id} failed: {e}',
                      file=sys.stderr)

        # Rank by activity so the cap sheds the least interesting boards, and
        # fold the tail into one series rather than dropping it silently.
        stats.sort(key=lambda s: (-(s['decided'] + sum(s['dispositions'].values())),
                                  s['board_id']))
        kept, tail = stats[:cls.MAX_BOARDS], stats[cls.MAX_BOARDS:]

        def labelled(stat):
            return stat['board_id']

        disp_samples, dec_samples, rate_samples, open_samples = [], [], [], []
        tail_disp, tail_dec = {}, {}
        for stat in kept:
            board = labelled(stat)
            for disposition in boards.review.DISPOSITIONS:
                disp_samples.append((
                    {'board': board, 'disposition': disposition},
                    stat['dispositions'].get(disposition, 0)))
            for state in BoardMetricsManager.DECISION_STATES:
                dec_samples.append(({'board': board, 'decision': state},
                                    stat['decisions'].get(state, 0)))
            # ABSENT, not zero, when nothing has been decided. A board nobody
            # has reviewed and a board where everything was rejected are
            # different facts; emitting 0 for both renders them identically.
            if stat['approval_rate'] is not None:
                rate_samples.append(({'board': board}, stat['approval_rate']))
            open_samples.append(({'board': board}, stat['open']))
        for stat in tail:
            for k, v in stat['dispositions'].items():
                tail_disp[k] = tail_disp.get(k, 0) + v
            for k, v in stat['decisions'].items():
                tail_dec[k] = tail_dec.get(k, 0) + v
        if tail:
            for disposition in boards.review.DISPOSITIONS:
                disp_samples.append((
                    {'board': cls.BOARD_OTHER, 'disposition': disposition},
                    tail_disp.get(disposition, 0)))
            for state in BoardMetricsManager.DECISION_STATES:
                dec_samples.append(({'board': cls.BOARD_OTHER, 'decision': state},
                                    tail_dec.get(state, 0)))
            open_samples.append(({'board': cls.BOARD_OTHER},
                                 sum(s['open'] for s in tail)))

        exp.gauge(
            cls.PREFIX + 'board_dispositions',
            'How board items ended, as reported by the agent that worked them. '
            'Watch for DISPOSITION INFLATION — a rising share of '
            'needs_rescoping usually means the agent found it the easy answer, '
            'not that the board got vaguer.',
            disp_samples)
        exp.gauge(
            cls.PREFIX + 'board_decisions',
            'What humans decided about staged writes. `partial` means some of '
            'an approved item\'s writes failed, which is not the same as '
            'approved.',
            dec_samples)
        exp.gauge(
            cls.PREFIX + 'board_approval_rate',
            'Approved (incl. partial) over all human decisions, 0-1. ABSENT '
            'for a board nobody has decided on yet — a zero would be '
            'indistinguishable from "everything was rejected". 100% suggests a '
            'candidate for autonomous mode; 40% suggests a prompt problem.',
            rate_samples)
        exp.gauge(
            cls.PREFIX + 'board_review_open',
            'Items currently awaiting a human decision — the review badge.',
            open_samples)
        return True

    # ── uploads (#556) ────────────────────────────────────────────────────

    @classmethod
    def _add_uploads(cls, exp, _metas):
        """The upload cap is an application limit, so unlike RAM and the PVC
        as a whole, cAdvisor can't see it. A cap of 0 means no limit."""
        usage = MetricsCollector.get_upload_usage()
        if 'error' in usage:
            return False
        exp.gauge(
            cls.PREFIX + 'upload_storage_used_bytes',
            'Bytes held by the managed upload directories. Falls when uploads '
            'are deleted.',
            [({}, usage['used_bytes'])])
        exp.gauge(
            cls.PREFIX + 'upload_storage_quota_bytes',
            'Cap on the managed upload directories (files.uploadQuota). 0 means '
            'no limit, so exclude 0 before dividing used by this.',
            [({}, usage['quota_bytes'])])
        return True

