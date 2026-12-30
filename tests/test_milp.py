import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from optimization.milp import optimize_battery
from models.battery import SOC_MIN, SOC_MAX

# 6 jeftinih, 6 skupih sati, pa opet isto
PRICES = ([40.0] * 6 + [200.0] * 6) * 2
E_MAX, DT, SOC0 = 20.0, 1.0, 0.5


def solve(eta=0.9, scenario="Baterija spojena na mrežu", prices=PRICES, **kw):
    pv = kw.pop("p_pv", [0.0] * len(prices))
    return optimize_battery(
        prices, pv, SOC0, E_MAX, eta, eta, 10.0, 0.5, 0.01, DT, scenario, **kw
    )


@pytest.mark.parametrize("eta", [1.0, 0.95, 0.8])
def test_energetska_bilanca_ukljucuje_gubitke(eta):
    soc, charge, discharge = solve(eta)
    assert sum(discharge) > 0
    for t in range(len(PRICES)):
        expected = soc[t] + (eta * charge[t] - discharge[t] / eta) * DT / E_MAX
        assert soc[t + 1] == pytest.approx(expected, abs=1e-5)


def test_granice_i_zavrsni_soc():
    soc, charge, discharge = solve()
    assert min(soc) >= SOC_MIN - 1e-6
    assert max(soc) <= SOC_MAX + 1e-6
    assert soc[-1] >= SOC0 - 1e-6
    assert max(charge + discharge) <= 10.0 + 1e-6


def test_nema_istodobnog_punjenja_i_praznjenja_uz_negativne_cijene():
    _, charge, discharge = solve(prices=[-50.0] * 12 + [100.0] * 12)
    assert all(c < 1e-5 or d < 1e-5 for c, d in zip(charge, discharge))


def test_pv_scenarij_pokriva_potrosnju():
    pv = [0.0] * 6 + [8.0] * 12 + [0.0] * 6
    load = [2.0] * 24
    _, charge, discharge, pv_load, grid = solve(
        scenario="PV + baterija", p_pv=pv, p_load=load
    )
    for t in range(24):
        assert pv_load[t] + discharge[t] + grid[t] == pytest.approx(2.0, abs=1e-5)
        assert pv_load[t] + charge[t] <= pv[t] + 1e-5
