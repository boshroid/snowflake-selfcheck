"""The role hierarchy, walked in Python.

Why this is not SQL: on a real account, every reference to SNOWFLAKE.ACCOUNT_USAGE.GRANTS_TO_ROLES
costs seconds of compilation, and a recursive CTE pays that once for its anchor and again for its
recursive term. So the tool reads the role-to-role grants once (source query AC_SRC_ROLE_EDGES) and
the role-to-user grants once (AC_SRC_USER_ROLES), and follows the chains here.

A chain is text that reads from the top down:  USER > ROLE_A > ROLE_B  means ROLE_B holds the
privilege, ROLE_B is granted to ROLE_A, and ROLE_A is granted to USER. For every pair the shortest
chain is kept; among chains of equal length, the one that sorts first as text.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ACCOUNT_ROLE_WORDS = {"ROLE", "ACCOUNT ROLE", "ACCOUNT_ROLE"}     # the docs write 'ACCOUNT ROLE'; accounts return 'ROLE'
DEFAULT_MAX_DEPTH = 10
MAX_DEPTH_LIMIT = 50
SEP = " > "


def _is_account_role(word) -> bool:
    return word is None or str(word).strip().upper() in ACCOUNT_ROLE_WORDS


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes") if v is not None else False


@dataclass
class RoleGraph:
    """Role-to-role grants. `parents[child]` are the roles `child` has been granted to: each of them
    can do everything `child` can."""
    parents: dict[str, set[str]] = field(default_factory=dict)
    max_depth: int = DEFAULT_MAX_DEPTH
    edges: int = 0
    ignored: int = 0                 # rows that were not an active account-role-to-account-role grant
    _cache: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_rows(cls, rows: list[dict] | None, max_depth: int | None = None, skip_session_parents: bool = False) -> "RoleGraph":
        """Build the graph from AC_SRC_ROLE_EDGES rows (CHILD_ROLE, PARENT_ROLE, and optionally GRANTED_ON,
        GRANTED_TO, DELETED_ON, PARENT_IS_SESSION_ROLE, MAX_CHAIN_DEPTH).

        The query already filters; this filters again, so a row that is revoked, or that involves a
        database, application or instance role, can never become an edge whatever the query returned.
        """
        rows = rows or []
        if max_depth is None:
            given = [r.get("MAX_CHAIN_DEPTH") for r in rows if r.get("MAX_CHAIN_DEPTH") is not None]
            try:
                max_depth = int(float(given[0])) if given else DEFAULT_MAX_DEPTH
            except (TypeError, ValueError):
                max_depth = DEFAULT_MAX_DEPTH
        g = cls(max_depth=max(0, min(int(max_depth), MAX_DEPTH_LIMIT)))
        for r in rows:
            child, parent = r.get("CHILD_ROLE"), r.get("PARENT_ROLE")
            if child in (None, "") or parent in (None, ""):
                g.ignored += 1
            elif r.get("DELETED_ON") is not None or not _is_account_role(r.get("GRANTED_ON")) \
                    or not _is_account_role(r.get("GRANTED_TO")):
                g.ignored += 1
            elif skip_session_parents and _truthy(r.get("PARENT_IS_SESSION_ROLE")):
                g.ignored += 1
            else:
                g.add_edge(str(child), str(parent))
        return g

    def add_edge(self, child: str, parent: str) -> None:
        if child == parent:
            self.ignored += 1
            return
        before = len(self.parents.get(child, ()))
        self.parents.setdefault(child, set()).add(parent)
        self.edges += len(self.parents[child]) - before
        self._cache.clear()

    def chains_up(self, start: str) -> dict[str, tuple[int, str]]:
        """Every role that can do what `start` can -> (steps, chain text ending in `start`).

        `start` itself is included with 0 steps. Breadth first, so the first time a role is reached is
        its shortest chain; a role already reached is never expanded again, which is also what stops
        a cycle. The walk ends after `max_depth` steps.
        """
        if start in self._cache:
            return self._cache[start]
        best: dict[str, tuple[int, str]] = {start: (0, start)}
        frontier = [start]
        depth = 0
        while frontier and depth < self.max_depth:
            depth += 1
            found: dict[str, str] = {}
            for role in frontier:
                tail = best[role][1]
                for parent in self.parents.get(role, ()):
                    if parent in best:
                        continue                      # reached earlier by a shorter or equal chain (or a cycle)
                    text = parent + SEP + tail
                    if parent not in found or text < found[parent]:
                        found[parent] = text
            for parent, text in found.items():
                best[parent] = (depth, text)
            frontier = sorted(found)
        self._cache[start] = best
        return best

    def path_to_public(self, holders) -> str | None:
        """The chain from PUBLIC down to one of `holders`, when PUBLIC can do what one of them can."""
        paths = [self.chains_up(h)["PUBLIC"][1] for h in set(holders) if "PUBLIC" in self.chains_up(h)]
        return min(paths) if paths else None


@dataclass
class Users:
    """Active users and the roles granted to them directly (AC_SRC_USER_ROLES rows)."""
    roles: dict[str, set[str]] = field(default_factory=dict)       # user -> roles
    user_type: dict[str, str] = field(default_factory=dict)
    default_role: dict[str, str | None] = field(default_factory=dict)
    max_accountadmin_users: int = 3

    @classmethod
    def from_rows(cls, rows: list[dict] | None) -> "Users":
        u = cls()
        for r in rows or []:
            name = r.get("USER_NAME")
            if name in (None, ""):
                continue
            name = str(name)
            u.roles.setdefault(name, set())
            u.user_type[name] = str(r.get("USER_TYPE") or "PERSON").upper()
            u.default_role[name] = r.get("DEFAULT_ROLE")
            if r.get("ROLE_NAME") not in (None, ""):
                u.roles[name].add(str(r["ROLE_NAME"]))
            if r.get("MAX_ACCOUNTADMIN_USERS") is not None:
                try:
                    u.max_accountadmin_users = int(float(r["MAX_ACCOUNTADMIN_USERS"]))
                except (TypeError, ValueError):
                    pass
        return u

    def __len__(self) -> int:
        return len(self.roles)


def reach(graph: RoleGraph, users: Users, holders) -> dict[str, tuple[int, str]]:
    """For each user who can do what one of `holders` can: (steps, 'USER > ... > HOLDER'), the shortest
    chain, ties broken by the chain text."""
    top: dict[str, tuple[int, str]] = {}          # role a user may hold -> best (steps, chain) to any holder
    for holder in set(holders):
        for role, cand in graph.chains_up(holder).items():
            if role not in top or cand < top[role]:
                top[role] = cand
    out: dict[str, tuple[int, str]] = {}
    for user, granted in users.roles.items():
        cands = [top[r] for r in granted if r in top]
        if cands:
            steps, text = min(cands)
            out[user] = (steps, user + SEP + text)
    return out
