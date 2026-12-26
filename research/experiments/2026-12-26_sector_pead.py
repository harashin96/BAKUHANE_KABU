"""モデルの進化: 決算短信の数字を業種の中の順位にする / 決算発表のあとの値動き(決算への反応)

使い方: python research/experiments/2026-12-26_sector_pead.py
検証台 research/lab/lab.py で採点(walk-forward、乱数10通りの平均、比べる相手 REF = M0_ens10)。試す案は3つ:
  M2_sec  : M1(今の特徴量 + 決算短信8個) + 会社予想の伸び・四半期の前年比を「同じ業種(33業種)の中の順位」にした2個
  M2_pead : M1 + 決算への反応(開示の前日の終値 → 開示から3営業日後の終値のリターン、全銘柄平均との差)と、その日の順位
  M2_both : M1 + 上の4個

なぜ効きそうか:
- 業種内の順位: 増益予想の大きさは業種で違う(景気敏感株は振れが大きい)。業種の中で比べた方が「その会社が良い」かが分かる
- 決算への反応: 良い決算で上がった銘柄は、その後もしばらく上がりやすい(決算後のドリフト、PEAD)。
  市場が決算をどう受け取ったかは、数字そのものより情報が多い(予想との比較を含むため)

先読みしない工夫:
- 決算への反応は「開示から3営業日後の終値」が出た日から使う(その日の大引けで分かる → 翌営業日の寄り付きで買う)
- 開示が引け後でも場中でも、前日の終値から測るのでどちらも含む。130営業日より古い開示は使わない
- 業種は J-Quants の銘柄一覧の最後の情報(業種変更はまれなので先読みの影響は小さいとみなす)
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research" / "lab"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import pandas as pd
import lab
from jpstocks import jquants as J
from jpstocks import kessan as K
from jqworld import jq_prices, jq_universe

t0 = time.time()
log = lambda *a: print(f"[{time.time() - t0:5.0f}s]", *a, flush=True)
S = lab.samples()
log("samples", S.shape)

# ---------- 1. 業種の中の順位
if not (lab.FEAT / "sector_rank.parquet").exists():
    uni = jq_universe()[["code", "sector33"]].drop_duplicates("code", keep="last")   # 同じ4桁の銘柄コードが2つある場合がある
    X = S[["code", "date", "e_fc_g", "e_q_yoy"]].merge(uni, on="code", how="left")
    X["sector33"] = X["sector33"].fillna("不明")
    for c in ["e_fc_g", "e_q_yoy"]:
        X["s_" + c[2:]] = X.groupby(["date", "sector33"])[c].rank(pct=True)
    lab.add_features(X[["code", "date", "s_fc_g", "s_q_yoy"]], "sector_rank")
    log("sector_rank", X[["s_fc_g", "s_q_yoy"]].notna().mean().round(3).to_dict())

# ---------- 2. 決算への反応
if not (lab.FEAT / "pead.parquet").exists():
    px = jq_prices().pivot(index="date", columns="code", values="adj_close").sort_index()
    dates, codes = px.index, px.columns
    f = K.tidy_fins(J.load("fins"))
    st = f[f["doc"].str.contains("FinancialStatements") & ~f["doc"].str.contains("REIT")]
    st = st[st["code"].isin(set(codes))].drop_duplicates(["code", "date"])
    d0 = dates.searchsorted(st["date"].to_numpy())        # 開示日(休日なら次の営業日)の位置
    ok = (d0 >= 1) & (d0 + 3 < len(dates))
    st, d0 = st[ok].copy(), d0[ok]
    ci = codes.get_indexer(st["code"])
    P = px.to_numpy()
    before, after = P[d0 - 1, ci], P[d0 + 3, ci]
    r = after / before - 1
    # 同じ期間の全銘柄平均(異常値を除くため ±50% で切る)
    R = np.log(px).diff(4).shift(0)          # close(t-4) → close(t) = 4営業日
    mk = (np.exp(R) - 1).clip(-0.5, 0.5).mean(axis=1).to_numpy()
    st["pead"] = np.clip(r - mk[d0 + 3], -0.5, 0.5)
    st["avail"] = dates[d0 + 3]
    st = st.dropna(subset=["pead"]).drop_duplicates(["code", "avail"], keep="last")
    pan = st.pivot(index="avail", columns="code", values="pead").reindex(index=dates).ffill(limit=130)
    sd = pd.DatetimeIndex(sorted(S["date"].unique()))
    long = pan.reindex(sd).stack().rename("e_pead").reset_index()
    long.columns = ["date", "code", "e_pead"]
    F = S[["code", "date"]].merge(long, on=["code", "date"], how="left")
    F["r_pead"] = F.groupby("date")["e_pead"].rank(pct=True)
    lab.add_features(F[["code", "date", "e_pead", "r_pead"]], "pead")
    log("pead", F["e_pead"].notna().mean().round(3), F["e_pead"].describe().round(3).to_dict())

S = lab.samples()
# 素の関係(参考): 決算への反応の5分位ごとの3か月後の順位の平均
q = S.dropna(subset=["e_pead", "exrank"])
q = q[q["date"] >= "2019-01-01"]
print("決算への反応の5分位 → 3か月後の順位の平均(0.5 が平均)")
print(q.groupby(pd.qcut(q["r_pead"], 5, labels=False))["exrank"].mean().round(4).to_string())
print(q.groupby([q["date"].dt.year, pd.qcut(q["r_pead"], 5, labels=False)])["exrank"].mean().unstack().round(3).to_string())

# ---------- 3. 検証台で採点
SEC, PEAD = ["s_fc_g", "s_q_yoy"], ["e_pead", "r_pead"]
CANDS = {
    "M2_sec": (lab.BASE + lab.EARN + SEC, "M1 + 決算短信の伸びを業種内の順位にした2個、乱数10通り"),
    "M2_pead": (lab.BASE + lab.EARN + PEAD, "M1 + 決算への反応(開示前日→3営業日後、市場との差)2個、乱数10通り"),
    "M2_both": (lab.BASE + lab.EARN + SEC + PEAD, "M1 + 業種内の順位2個 + 決算への反応2個、乱数10通り"),
}
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 30)
rows = []
for name, (cols, desc) in CANDS.items():
    lab.predict(name, cols, seeds=10)
    for kind in ["final", "top5"]:
        row = lab.record(name, desc, kind=kind)
        rows.append(row)
    log("done", name)
for ref in ["M0_ens10", "M1_ens10"]:
    for kind in ["final", "top5"]:
        r, _ = lab.evaluate(ref, kind)
        rows.append({"name": ref, "kind": kind, **{k: round(v, 2) for k, v in r.items()}})
R = pd.DataFrame(rows).drop(columns=["desc", "note", "date"], errors="ignore")
print(R.to_string(index=False))
# M1_ens10 との差(決算短信入りの M1 に足した分の効果)
for name in CANDS:
    for kind in ["final", "top5"]:
        c = lab.compare(name, "M1_ens10", kind)
        print(f"{name} {kind} M1_ens10 との差 {c['REFとの差%']:+.2f}%  t {c['差のt']:.2f}  上回った年 {c['上回った年']}/{c['年数']}")
log("end")
