import json
import math
import os
import random
import re
from collections import defaultdict
from datetime import datetime, timezone
from functools import cmp_to_key

# ==============================================================================
# 1. CONFIGURATION & PARAMETERS
# ==============================================================================
SIMULATION_RUNS = 25000
HOME_ICE_ADVANTAGE = 0.35
VOLATILITY_FACTOR = 0.70
BASE_GOALS = 3.2

# Blended League Last-10 Rating Parameters (matches simulate_season.py)
LAST_10_GAMES = 10
LAST_10_WEIGHT = 0.70
MAX_MARGIN_CAP = 7.0
MARGIN_TO_RATING_FACTOR = 0.75

# Pool-stage Overtime rule (3-2-1-0 with ties):
# - Regulation Win / Loss: 3 pts / 0 pts
# - Tied after regulation -> OT:
#     * OT ends in a Tie (prob OT_TIE_PROB): 1 pt each
#     * OT Win / Loss: Winner gets 2 pts, Loser gets 1 pt (+1 goal to winner)
OT_TIE_PROB = 0.35

# Cutoff separating Lakeshore regular season from playoffs
REGULAR_SEASON_END_STR = "2027-01-31"
REGULAR_SEASON_END_DATE = datetime.strptime(REGULAR_SEASON_END_STR, "%Y-%m-%d").date()

# Official Lakeshore Playoff Group Seed Mappings (10 teams, 2 pools of 5, 8 GP each)
LAKESHORE_POOLS = {
    "Pool A": [1, 4, 6, 8, 10],
    "Pool B": [2, 3, 5, 7, 9]
}

# ==============================================================================
# 2. HELPERS & DATE PARSING
# ==============================================================================
def parse_date_obj(d_str):
    if not d_str or str(d_str).strip() in ["-", "TBD", "None", ""]:
        return None
    s = str(d_str).strip()
    m = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
        except ValueError:
            return None
    m2 = re.search(r'(\d{1,2})[-/](\d{1,2})[-/](\d{4})', s)
    if m2:
        try:
            return datetime(int(m2.group(3)), int(m2.group(1)), int(m2.group(2))).date()
        except ValueError:
            return None
    return None


def sample_poisson(lam):
    L = math.exp(-lam)
    k, p = 0, 1.0
    while p > L:
        k += 1
        p *= random.random()
    return k - 1


def simulate_regulation_score(r_home, r_away):
    """Simulates regulation scoreline using softened rating delta."""
    delta = (r_home + HOME_ICE_ADVANTAGE) - r_away
    expected_margin = delta * VOLATILITY_FACTOR
    lam_h = max(0.5, BASE_GOALS + expected_margin / 2.0)
    lam_a = max(0.5, BASE_GOALS - expected_margin / 2.0)
    return sample_poisson(lam_h), sample_poisson(lam_a)


def resolve_ot_winner(r_home, r_away):
    """Logistic win probability for sudden-death OT (slight home/rating edge)."""
    delta = (r_home + (HOME_ICE_ADVANTAGE * 0.5)) - r_away
    p_home = 1.0 / (1.0 + math.exp(-delta * 0.25))
    return "home" if random.random() < p_home else "away"


def simulate_pool_game(r_home, r_away):
    """
    Lakeshore pool play (3-2-1-0 with ties):
      - Regulation Win/Loss: 3 pts / 0 pts
      - Regulation Tie -> OT:
          * OT Tie (prob OT_TIE_PROB): 1 pt each
          * OT Win/Loss: Winner gets 2 pts, Loser gets 1 pt (+1 goal to winner)
    Returns: (gh, gv, h_pts, a_pts, h_win, a_win)
    """
    gh, gv = simulate_regulation_score(r_home, r_away)
    if gh > gv:
        return gh, gv, 3, 0, 1, 0
    if gv > gh:
        return gh, gv, 0, 3, 0, 1

    if random.random() < OT_TIE_PROB:
        return gh, gv, 1, 1, 0, 0
    if resolve_ot_winner(r_home, r_away) == "home":
        return gh + 1, gv, 2, 1, 1, 0
    return gh, gv + 1, 1, 2, 0, 1


def simulate_knockout_game(r_home, r_away):
    """Simulates an elimination game (no ties allowed — decided by OT/SO)."""
    gh, gv = simulate_regulation_score(r_home, r_away)
    if gh > gv:
        return True
    if gv > gh:
        return False
    return resolve_ot_winner(r_home, r_away) == "home"


def calc_series_win_prob(team_a, team_b, ratings, seeds, a_is_home_advantage=None, w_a=0, w_b=0, runs=4000):
    """Estimates exact best-of-3 series win probability for team_a vs team_b."""
    if w_a >= 2:
        return 100.0, 0.0
    if w_b >= 2:
        return 0.0, 100.0

    if a_is_home_advantage is None:
        a_is_hi = seeds[team_a] <= seeds[team_b]
    else:
        a_is_hi = a_is_home_advantage

    if a_is_hi:
        hi, lo = team_a, team_b
        start_hi, start_lo = w_a, w_b
    else:
        hi, lo = team_b, team_a
        start_hi, start_lo = w_b, w_a

    r_hi, r_lo = ratings[hi], ratings[lo]
    hi_wins = 0
    for _ in range(runs):
        wh, wl = start_hi, start_lo
        g = wh + wl + 1
        while wh < 2 and wl < 2:
            if g in (1, 3):
                if simulate_knockout_game(r_hi, r_lo):
                    wh += 1
                else:
                    wl += 1
            else:
                if simulate_knockout_game(r_lo, r_hi):
                    wl += 1
                else:
                    wh += 1
            g += 1
        if wh == 2:
            hi_wins += 1

    p_hi = round((hi_wins / runs) * 100.0, 1)
    p_lo = round(100.0 - p_hi, 1)
    return (p_hi, p_lo) if a_is_hi else (p_lo, p_hi)


def simulate_best_of_3(home_adv_team, away_adv_team, ratings):
    """
    Best-of-3 series where home_adv_team hosts Games 1 & 3,
    and away_adv_team hosts Game 2.
    Returns: (winner, loser)
    """
    r_hi, r_lo = ratings[home_adv_team], ratings[away_adv_team]
    w_hi, w_lo = 0, 0
    game_num = 1

    while w_hi < 2 and w_lo < 2:
        if game_num in (1, 3):
            if simulate_knockout_game(r_hi, r_lo):
                w_hi += 1
            else:
                w_lo += 1
        else:
            if simulate_knockout_game(r_lo, r_hi):
                w_lo += 1
            else:
                w_hi += 1
        game_num += 1

    return (home_adv_team, away_adv_team) if w_hi == 2 else (away_adv_team, home_adv_team)


def build_pool_schedule(pool_teams, seeds):
    """5-team pool double round-robin (1 home, 1 away per pair -> 8 GP each)."""
    schedule = []
    n = len(pool_teams)
    ordered = sorted(pool_teams, key=lambda t: seeds[t])
    for i in range(n):
        for j in range(i + 1, n):
            t_hi, t_lo = ordered[i], ordered[j]
            schedule.append((t_hi, t_lo))
            schedule.append((t_lo, t_hi))
    return schedule


def make_tiebreaker(pts, wins, gf, ga, h2h_pts):
    """Same tiebreaker order as simulate_season.py: Pts -> H2H -> Wins -> GF/(GF+GA) -> GA -> GF."""
    def compare(t1, t2):
        if pts[t1] != pts[t2]:
            return 1 if pts[t1] > pts[t2] else -1

        h1 = h2h_pts.get((t1, t2), 0)
        h2 = h2h_pts.get((t2, t1), 0)
        if h1 != h2:
            return 1 if h1 > h2 else -1

        if wins[t1] != wins[t2]:
            return 1 if wins[t1] > wins[t2] else -1

        gf1, ga1 = gf[t1], ga[t1]
        gf2, ga2 = gf[t2], ga[t2]
        pct1 = gf1 / (gf1 + ga1) if (gf1 + ga1) > 0 else 0.0
        pct2 = gf2 / (gf2 + ga2) if (gf2 + ga2) > 0 else 0.0
        if abs(pct1 - pct2) > 1e-6:
            return 1 if pct1 > pct2 else -1

        if ga1 != ga2:
            return 1 if ga1 < ga2 else -1

        if gf1 != gf2:
            return 1 if gf1 > gf2 else -1

        return 1 if random.random() > 0.5 else -1

    return compare


# ==============================================================================
# 3. DATA LOADING & LIVE PLAYOFF DETECTION
# ==============================================================================
def load_inputs():
    with open("simulation_results.json", "r", encoding="utf-8") as f:
        sim_data = json.load(f)

    master_db = {}
    if os.path.exists("master_teams.json"):
        with open("master_teams.json", "r", encoding="utf-8") as f:
            master_db = json.load(f)

    omha_games = []
    if os.path.exists("omha_raw_data.json"):
        with open("omha_raw_data.json", "r", encoding="utf-8") as f:
            omha_games = json.load(f).get("games", [])

    return sim_data.get("results", {}), master_db, omha_games


def build_team_resolver(master_db):
    lookup = {}
    for cohort, teams in master_db.items():
        lookup[cohort] = {}
        for team_name, meta in teams.items():
            league = meta.get("league")
            clean_k = re.sub(r'[^A-Z0-9]', '', team_name.upper())
            lookup[cohort][clean_k] = (team_name, league)
            for alias in meta.get("aliases", []):
                alias_k = re.sub(r'[^A-Z0-9]', '', alias.upper())
                lookup[cohort][alias_k] = (team_name, league)
    return lookup


def resolve_team(lookup, cohort, name):
    clean = re.sub(r'[^A-Z0-9]', '', str(name or '').upper())
    if clean in lookup.get(cohort, {}):
        return lookup[cohort][clean]
    for k, v in lookup.get(cohort, {}).items():
        if k in clean or clean in k:
            return v
    return None, None


def get_live_playoff_games(cohort, omha_games, resolver):
    """Extracts any Lakeshore games dated strictly after Jan 31."""
    completed = []
    for g in omha_games:
        if g.get("cohort") != cohort:
            continue
        d_obj = parse_date_obj(g.get("date"))
        if not d_obj or d_obj <= REGULAR_SEASON_END_DATE:
            continue

        h_can, h_lg = resolve_team(resolver, cohort, g.get("home_name"))
        v_can, v_lg = resolve_team(resolver, cohort, g.get("visitor_name"))
        if not h_can or not v_can:
            continue
        if h_lg != "Lakeshore" or v_lg != "Lakeshore":
            continue

        if str(g.get("status", "")).lower() == "final":
            hg = g.get("home_goals")
            vg = g.get("visitor_goals")
            if hg is not None and vg is not None:
                completed.append({
                    "date": str(g.get("date")),
                    "home": h_can,
                    "visitor": v_can,
                    "home_goals": int(hg),
                    "visitor_goals": int(vg)
                })
    return completed


def compute_blended_last10_ratings(teams_data, mhr_map, live_completed):
    """Blended rating: 70% League Last-10 (opponent-adjusted, ±7 goal cap) + 30% season MHR."""
    team_games = defaultdict(list)
    for t in teams_data:
        name = t["team_name"]
        for cg in t.get("completed_games", []):
            tg = cg.get("team_goals")
            og = cg.get("opp_goals")
            if tg is not None and og is not None:
                team_games[name].append({
                    "date": str(cg.get("date", "")),
                    "opponent": cg.get("opponent"),
                    "team_goals": int(tg),
                    "opp_goals": int(og)
                })

    for cg in live_completed:
        team_games[cg["home"]].append({
            "date": cg["date"],
            "opponent": cg["visitor"],
            "team_goals": cg["home_goals"],
            "opp_goals": cg["visitor_goals"]
        })
        team_games[cg["visitor"]].append({
            "date": cg["date"],
            "opponent": cg["home"],
            "team_goals": cg["visitor_goals"],
            "opp_goals": cg["home_goals"]
        })

    blended = {}
    for t in teams_data:
        name = t["team_name"]
        r_mhr = mhr_map.get(name, 82.0)
        games = sorted(team_games.get(name, []), key=lambda x: x["date"])
        recent = games[-LAST_10_GAMES:]

        if recent:
            opp_rtgs = [mhr_map.get(g["opponent"], 82.0) for g in recent]
            margins = [
                max(-MAX_MARGIN_CAP, min(MAX_MARGIN_CAP, float(g["team_goals"] - g["opp_goals"])))
                for g in recent
            ]
            avg_opp = sum(opp_rtgs) / len(opp_rtgs)
            avg_mgn = sum(margins) / len(margins)
            r_last10 = avg_opp + (avg_mgn * MARGIN_TO_RATING_FACTOR)

            w_actual = LAST_10_WEIGHT * (len(recent) / float(LAST_10_GAMES))
            w_mhr = 1.0 - w_actual
            blended[name] = (w_mhr * r_mhr) + (w_actual * r_last10)
        else:
            blended[name] = r_mhr

    return blended


# ==============================================================================
# 4. MAIN MONTE CARLO ENGINE
# ==============================================================================
def run_cohort_simulation(cohort, teams_data, omha_games, resolver):
    # Match index.html renderPoolCards() EXACTLY: sort by proj_finish ascending
    sorted_teams = sorted(
        teams_data,
        key=lambda x: (x.get("proj_finish", 99.0), -x.get("proj_pts_avg", 0.0))
    )

    mhr_ratings = {}
    seeds = {}
    for rank, t in enumerate(sorted_teams, 1):
        name = t["team_name"]
        mhr_ratings[name] = float(t.get("mhr_rating") or 82.0)
        seeds[name] = rank

    # Exact same seed-to-pool mapping as POOL_DEFINITIONS in index.html
    pool_map = {}
    team_to_pool = {}
    for pool_name, seed_list in LAKESHORE_POOLS.items():
        members = []
        for s in seed_list:
            if 1 <= s <= len(sorted_teams):
                team_name = sorted_teams[s - 1]["team_name"]
                members.append(team_name)
                team_to_pool[team_name] = pool_name
        pool_map[pool_name] = members

    live_completed = get_live_playoff_games(cohort, omha_games, resolver)
    mode = "live" if len(live_completed) > 0 else "projected"

    ratings = compute_blended_last10_ratings(sorted_teams, mhr_ratings, live_completed)

    pool_schedules = {p: build_pool_schedule(members, seeds) for p, members in pool_map.items()}

    base_gp = defaultdict(int)
    base_pts = defaultdict(int)
    base_wins = defaultdict(int)
    base_losses = defaultdict(int)
    base_ties = defaultdict(int)
    base_gf = defaultdict(int)
    base_ga = defaultdict(int)
    base_h2h = defaultdict(int)

    if mode == "live":
        remaining_scheds = {p: list(s) for p, s in pool_schedules.items()}
        for cg in live_completed:
            h, v = cg["home"], cg["visitor"]
            hg, vg = cg["home_goals"], cg["visitor_goals"]
            pool_name = team_to_pool.get(h)
            if pool_name and team_to_pool.get(v) == pool_name:
                base_gp[h] += 1
                base_gp[v] += 1
                base_gf[h] += hg
                base_ga[h] += vg
                base_gf[v] += vg
                base_ga[v] += hg
                if hg > vg:
                    base_pts[h] += 3
                    base_wins[h] += 1
                    base_losses[v] += 1
                    base_h2h[(h, v)] += 3
                elif vg > hg:
                    base_pts[v] += 3
                    base_wins[v] += 1
                    base_losses[h] += 1
                    base_h2h[(v, h)] += 3
                else:
                    base_pts[h] += 1
                    base_pts[v] += 1
                    base_ties[h] += 1
                    base_ties[v] += 1
                    base_h2h[(h, v)] += 1
                    base_h2h[(v, h)] += 1

                if (h, v) in remaining_scheds[pool_name]:
                    remaining_scheds[pool_name].remove((h, v))
        pool_schedules = remaining_scheds

    # Counters
    pool_pts_sum = defaultdict(float)
    pool_rank_sum = defaultdict(float)
    cnt_advance = defaultdict(int)   # Semifinals (Top 2 per pool = 4 teams)
    cnt_finals = defaultdict(int)    # Also OMHA Championships berth (2 teams)
    cnt_title = defaultdict(int)

    for _ in range(SIMULATION_RUNS):
        pool_rankings = {}

        # 1. Simulate Pool Stage (3-2-1-0 with ties)
        for pool_name, members in pool_map.items():
            pts = {t: base_pts[t] for t in members}
            wins = {t: base_wins[t] for t in members}
            gf = {t: base_gf[t] for t in members}
            ga = {t: base_ga[t] for t in members}
            h2h = {k: v for k, v in base_h2h.items() if k[0] in members and k[1] in members}

            for h, v in pool_schedules[pool_name]:
                gh, gv, hp, vp, hw, vw = simulate_pool_game(ratings[h], ratings[v])
                gf[h] += gh
                ga[h] += gv
                gf[v] += gv
                ga[v] += gh
                pts[h] += hp
                pts[v] += vp
                wins[h] += hw
                wins[v] += vw
                h2h[(h, v)] = h2h.get((h, v), 0) + hp
                h2h[(v, h)] = h2h.get((v, h), 0) + vp

            comp = make_tiebreaker(pts, wins, gf, ga, h2h)
            ranked_pool = sorted(members, key=cmp_to_key(comp), reverse=True)
            for p_rk, t in enumerate(ranked_pool, 1):
                pool_pts_sum[t] += pts[t]
                pool_rank_sum[t] += p_rk
            pool_rankings[pool_name] = ranked_pool

        a1, a2 = pool_rankings["Pool A"][0], pool_rankings["Pool A"][1]
        b1, b2 = pool_rankings["Pool B"][0], pool_rankings["Pool B"][1]

        for t in (a1, a2, b1, b2):
            cnt_advance[t] += 1

        # 2. Crossover Semifinals (Best-of-3 with OT; pool winners host Games 1 & 3)
        sf1_w, _ = simulate_best_of_3(a1, b2, ratings)
        sf2_w, _ = simulate_best_of_3(b1, a2, ratings)

        cnt_finals[sf1_w] += 1
        cnt_finals[sf2_w] += 1

        # 3. Championship Final (Best-of-3 with OT; higher regular-season seed hosts Games 1 & 3)
        hi_f, lo_f = (sf1_w, sf2_w) if seeds[sf1_w] <= seeds[sf2_w] else (sf2_w, sf1_w)
        champ, _ = simulate_best_of_3(hi_f, lo_f, ratings)
        cnt_title[champ] += 1

    # Compile output team rows
    output_teams = []
    team_by_name = {}
    for t in sorted_teams:
        name = t["team_name"]
        gp = base_gp[name]
        pts = base_pts[name]
        # 3 points max per game in Lakeshore pool play
        pt_pct = round((pts / (gp * 3)) * 100.0, 1) if gp > 0 else 0.0
        omha_pct = round((cnt_finals[name] / SIMULATION_RUNS) * 100.0, 1)
        row = {
            "team_name": name,
            "reg_season_seed": seeds[name],
            "pool": team_to_pool[name],
            "effective_rating": round(ratings[name], 2),
            "pool_gp": 8,
            "current_gp": gp,
            "current_w": base_wins[name],
            "current_l": base_losses[name],
            "current_t": base_ties[name],
            "current_pts": pts,
            "pt_pct": pt_pct,
            "proj_pool_pts": round(pool_pts_sum[name] / SIMULATION_RUNS, 1),
            "proj_pool_fin": round(pool_rank_sum[name] / SIMULATION_RUNS, 1),
            "advance_to_knockout_pct": round((cnt_advance[name] / SIMULATION_RUNS) * 100.0, 1),
            "reach_finals_pct": omha_pct,
            "omha_champs_pct": omha_pct,
            "win_title_pct": round((cnt_title[name] / SIMULATION_RUNS) * 100.0, 1)
        }
        output_teams.append(row)
        team_by_name[name] = row

    # Build Projected Knockout Bracket (A1 vs B2, B1 vs A2)
    pool_a_sorted = sorted(
        pool_map["Pool A"],
        key=lambda n: (team_by_name[n]["proj_pool_pts"], team_by_name[n]["advance_to_knockout_pct"]),
        reverse=True
    )
    pool_b_sorted = sorted(
        pool_map["Pool B"],
        key=lambda n: (team_by_name[n]["proj_pool_pts"], team_by_name[n]["advance_to_knockout_pct"]),
        reverse=True
    )
    pa1, pa2 = pool_a_sorted[0], pool_a_sorted[1]
    pb1, pb2 = pool_b_sorted[0], pool_b_sorted[1]

    sf1_p1, sf1_p2 = calc_series_win_prob(pa1, pb2, ratings, seeds, a_is_home_advantage=True)
    sf2_p1, sf2_p2 = calc_series_win_prob(pb1, pa2, ratings, seeds, a_is_home_advantage=True)

    sf1_w = pa1 if sf1_p1 >= sf1_p2 else pb2
    sf2_w = pb1 if sf2_p1 >= sf2_p2 else pa2

    gf_p1, gf_p2 = calc_series_win_prob(sf1_w, sf2_w, ratings, seeds)

    def make_series_obj(label, t1, t2, p1, p2, w1=0, w2=0, active=False):
        return {
            "label": label,
            "active": active,
            "team1": {"name": t1, "seed": seeds[t1], "pool": team_to_pool[t1], "adv_pct": p1, "wins": w1},
            "team2": {"name": t2, "seed": seeds[t2], "pool": team_to_pool[t2], "adv_pct": p2, "wins": w2}
        }

    bracket = {
        "semifinals": [
            make_series_obj("SF 1: A1 vs B2 (Best of 3)", pa1, pb2, sf1_p1, sf1_p2),
            make_series_obj("SF 2: B1 vs A2 (Best of 3)", pb1, pa2, sf2_p1, sf2_p2)
        ],
        "finals": make_series_obj("Championship Final (Best of 3)", sf1_w, sf2_w, gf_p1, gf_p2)
    }

    remaining_fixtures = []
    for pool_name, sched in pool_schedules.items():
        for h, v in sched:
            remaining_fixtures.append({"pool": pool_name, "home": h, "away": v})

    output_teams.sort(key=lambda x: (x["win_title_pct"], x["omha_champs_pct"]), reverse=True)
    return {
        "mode": mode,
        "live_completed_games": len(live_completed),
        "pools": pool_map,
        "teams": output_teams,
        "bracket": bracket,
        "remaining_pool_games": remaining_fixtures
    }


def main():
    sim_results, master_db, omha_games = load_inputs()
    resolver = build_team_resolver(master_db)

    final_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "league": "Lakeshore",
        "simulations_count": SIMULATION_RUNS,
        "regular_season_cutoff": REGULAR_SEASON_END_STR,
        "ot_tie_prob": OT_TIE_PROB,
        "last_10_weight": LAST_10_WEIGHT,
        "max_margin_cap": MAX_MARGIN_CAP,
        "cohorts": {}
    }

    for cohort in ["U11 AA", "U14 AA"]:
        teams_data = sim_results.get(cohort, {}).get("Lakeshore", [])
        if not teams_data:
            print(f"[!] No Lakeshore data found for {cohort} in simulation_results.json")
            continue

        res = run_cohort_simulation(cohort, teams_data, omha_games, resolver)
        final_payload["cohorts"][cohort] = res

        print(f"\n🏆 Lakeshore Playoff Projections: [{cohort}]  (Mode: {res['mode'].upper()} | {SIMULATION_RUNS:,} runs)")
        print(f"{'Seed':<4} | {'Pool':<6} | {'Team':<25} | {'EffRtg':<6} | {'PoolPts':<7} | {'Adv %':<6} | {'OMHA %':<7} | {'Title %'}")
        print("-" * 88)
        for row in res["teams"]:
            print(
                f"#{row['reg_season_seed']:<3} | {row['pool']:<6} | {row['team_name'][:23]:<25} | "
                f"{row['effective_rating']:<6.2f} | {row['proj_pool_pts']:<7.1f} | {row['advance_to_knockout_pct']:<5.1f}% | "
                f"{row['omha_champs_pct']:<6.1f}% | {row['win_title_pct']:<5.1f}%"
            )

    with open("playoffs_lakeshore.json", "w", encoding="utf-8") as f:
        json.dump(final_payload, f, indent=2)
    print("\n✅ Saved results to playoffs_lakeshore.json")


if __name__ == "__main__":
    main()
