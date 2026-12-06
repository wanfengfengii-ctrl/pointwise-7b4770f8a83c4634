"""Capacity reasoning over still-possible actual-debit outcomes.

The allocation desk only knows debits that have already been核回 (confirmed
postings).  An outstanding offline voucher is a permit whose real debit may
still be:

* not happened at all, or
* a full payment of the voucher amount from any one of its approved funds.

New applications are judged against every such outcome world; the allocations
used in different worlds may differ.  When an ordinary promise is actually
redeemed, however, its debit is one fixed split, and that single split must
keep every other valid commitment fundable in every possible world.
"""
from collections import Counter, deque

from funds.balances import list_balances
from promises.reservations import list_confirmed_spend, list_reservations


class _FlowEdge:
    __slots__ = ('to', 'rev', 'cap')

    def __init__(self, to, rev, cap):
        self.to = to
        self.rev = rev
        self.cap = cap


def _max_flow(graph, source, sink):
    """Edmonds-Karp max flow; capacities are arbitrary positive ints."""
    total_flow = 0
    node_count = len(graph)
    while True:
        parent = [None] * node_count
        parent[source] = (source, -1)
        queue = deque([source])
        while queue and parent[sink] is None:
            node = queue.popleft()
            for index, edge in enumerate(graph[node]):
                if edge.cap > 0 and parent[edge.to] is None:
                    parent[edge.to] = (node, index)
                    queue.append(edge.to)
        if parent[sink] is None:
            return total_flow
        bottleneck = None
        node = sink
        while node != source:
            previous, index = parent[node]
            capacity = graph[previous][index].cap
            bottleneck = capacity if bottleneck is None else min(bottleneck, capacity)
            node = previous
        node = sink
        while node != source:
            previous, index = parent[node]
            edge = graph[previous][index]
            edge.cap -= bottleneck
            graph[node][edge.rev].cap += bottleneck
            node = previous
        total_flow += bottleneck


def jointly_feasible(capacities, demands):
    """Whether every demand (amount, allowed funds) can be allocated.

    ``capacities`` maps fund -> remaining integer capacity.  ``demands`` is a
    list of ``(amount, scope_tuple)``.  This is a source->demand->fund->sink
    bipartite flow problem.
    """
    demands = [(amount, tuple(scope)) for amount, scope in demands if amount > 0]
    required = sum(amount for amount, _ in demands)
    if required == 0:
        return True
    funds = list(capacities)
    fund_index = {fund: index for index, fund in enumerate(funds)}
    demand_start = 1
    fund_start = demand_start + len(demands)
    sink = fund_start + len(funds)
    graph = [[] for _ in range(sink + 1)]

    def add_edge(left, right, capacity):
        graph[left].append(_FlowEdge(right, len(graph[right]), capacity))
        graph[right].append(_FlowEdge(left, len(graph[left]) - 1, 0))

    for index, (amount, scope) in enumerate(demands):
        demand_node = demand_start + index
        add_edge(0, demand_node, amount)
        for fund in scope:
            if fund in fund_index:
                # One demand can never push more than its whole amount.
                add_edge(demand_node, fund_start + fund_index[fund], amount)
    for index, fund in enumerate(funds):
        add_edge(fund_start + index, sink, max(0, capacities.get(fund, 0)))
    return _max_flow(graph, 0, sink) == required


def session_deposits(db, session):
    """Effective deposited amount per account fund, in account order."""
    return {row.fund: row.deposited for row in list_balances(db, session)}


def session_spent(db, session):
    """Confirmed actual debits per fund (核回后的实扣)."""
    spent = Counter()
    for receipt in list_confirmed_spend(db, session):
        spent.update(receipt['allocations'])
    return spent


def voucher_worlds(db, session):
    """All possible actual-debit maps for unsettled vouchers.

    At most one unsettled voucher exists per session (enforced by the schema
    and the issue path), but the cartesian expansion is generic.
    """
    worlds = [Counter()]
    for hold in list_reservations(db, session):
        if hold.kind != 'voucher':
            continue
        expanded = []
        for world in worlds:
            expanded.append(Counter(world))  # voucher never actually debited
            for fund in hold.funds:
                outcome = Counter(world)
                outcome[fund] += hold.amount
                expanded.append(outcome)
        worlds = expanded
    return worlds


def world_capacities(deposits, spent, world):
    return {fund: deposits.get(fund, 0) - spent.get(fund, 0) - world.get(fund, 0)
            for fund in deposits}


def application_outcome(db, session, amount, scope, other_demands):
    """Classify a new application against every possible outcome world.

    Returns ``all_feasible`` (commit), ``any_feasible`` (pending) and the
    per-world flags.  Existing commitments may use a different split in each
    world.
    """
    deposits = session_deposits(db, session)
    spent = session_spent(db, session)
    worlds = voucher_worlds(db, session)
    flags = []
    for world in worlds:
        capacities = world_capacities(deposits, spent, world)
        flags.append(jointly_feasible(capacities, list(other_demands) + [(amount, scope)]))
    feasible = sum(flags)
    return {'world_count': len(worlds), 'feasible_count': feasible,
            'all_feasible': feasible == len(worlds), 'any_feasible': feasible > 0,
            'flags': flags}


def voucher_outcomes_feasible(db, session, amount, scope, other_demands):
    """After signing a voucher, every fund outcome must still honour others."""
    deposits = session_deposits(db, session)
    spent = session_spent(db, session)
    outcomes = [Counter()]
    outcomes.extend(Counter({fund: amount}) for fund in scope)
    for world in outcomes:
        capacities = world_capacities(deposits, spent, world)
        if not jointly_feasible(capacities, other_demands):
            return False
    return True


def _candidate_is_safe(split, amount, scope, deposits, spent, worlds, other_demands):
    if not isinstance(split, dict) or not split:
        return False
    if sum(split.values()) != amount:
        return False
    if set(split) - set(scope):
        return False
    if any(type(value) is not int or value <= 0 for value in split.values()):
        return False
    for world in worlds:
        capacities = {}
        for fund, deposited in deposits.items():
            remaining = (deposited - spent.get(fund, 0) - world.get(fund, 0)
                        - split.get(fund, 0))
            if remaining < 0:
                return False
            capacities[fund] = remaining
        if not jointly_feasible(capacities, other_demands):
            return False
    return True


def find_protective_split(amount, scope, deposits, spent, worlds, other_demands,
                          preferred=None):
    """Find the one fixed debit split for a promise redemption.

    The split must itself be payable in every world and must leave enough
    capacity for every *other* open commitment in every world (those may
    still adapt their own splits per world).

    The previously planned reservation split is preferred when it still meets
    the condition, so a resumed request keeps its original allocation.  The
    canonical fallback consumes funds in account order (甲 then 乙).
    """
    scope = tuple(scope)
    if preferred and _candidate_is_safe(preferred, amount, scope, deposits, spent,
                                        worlds, other_demands):
        return {fund: value for fund, value in preferred.items() if value > 0}

    # Worst-case voucher claim per fund across the possible worlds.
    worst_claim = Counter()
    for world in worlds:
        for fund, value in world.items():
            worst_claim[fund] = max(worst_claim.get(fund, 0), value)

    # Single-fund other commitments are forced onto their fund; multi-fund
    # commitments are checked exactly by the flow oracle below.
    forced = Counter()
    for other_amount, other_scope in other_demands:
        if len(tuple(other_scope)) == 1:
            forced[tuple(other_scope)[0]] += other_amount

    bounds = {fund: deposits.get(fund, 0) - spent.get(fund, 0)
              - worst_claim.get(fund, 0) - forced.get(fund, 0)
              for fund in deposits}

    # Greedy account-order allocation inside the robust per-fund bounds.
    candidate = {}
    remaining = amount
    for fund in deposits:
        if fund not in scope or bounds.get(fund, 0) <= 0:
            continue
        consumed = min(remaining, bounds[fund])
        if consumed > 0:
            candidate[fund] = consumed
            remaining -= consumed
        if remaining == 0:
            break
    if remaining == 0 and _candidate_is_safe(candidate, amount, scope, deposits,
                                             spent, worlds, other_demands):
        return candidate
    return None
