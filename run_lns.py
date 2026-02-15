import random
import time
from copy import deepcopy
from multiprocessing import Pool, cpu_count
from typing import Optional, Any, Iterable

import LNS
import data
from LNS import (
    clean_up2_construct,
    pop_based_construct,
    destruct_construct,
    ls_destruct_construct,
    clean_up_construct,
)
from utility import Timer, FullInstanceData, Solution, calculate_segment_time_limit

import csv
import os
import optuna


def run_LNS(args):
    full_instance_data, destroy_ops, preprocess_ops, h, in_best, in_curr, prev_best, timer, config = args
    return LNS.LNS(
        full_instance_data,
        timer,
        destroy_ops,
        preprocess_ops,
        in_best,
        in_curr,
        prev_best,
        pop_based_threshold=h,
        config=config,
    )


def prepare_input(full_instance_data: FullInstanceData, operators, thresholds: list[Optional[float]],
                  best_candidate: Optional[Solution],
                  previous_results: list[dict[str, Any]], jobs1: int,
                  jobs2: int, timer: Timer, config: dict):
    inputs = []
    for j in range(jobs1 + jobs2):
        ops = operators[j]
        h = thresholds[j]
        prev = previous_results[j]
        in_best = best_candidate if (j < jobs1 and best_candidate.objective[0] == 0) else prev["candidate"]
        in_curr = prev["current"]
        prev_best = prev["candidate"]
        new_timer = deepcopy(timer)
        new_timer.set_time_to_best(prev["time_to_best"])
        inputs.append((full_instance_data, ops[0], ops[1], h, in_best, in_curr, prev_best, new_timer, config))
    return inputs


def get_best_candidate(results: Iterable[dict[str, Any]]):
    return min(
        (res["candidate"] for res in results),
        key=lambda sol: sol.objective,
        default=None,
    )


def run_multistart_LNS(full_instance_data: FullInstanceData, segment_time_limit: float, n_workers: int, operator_sets, config):
    timer = Timer(segment_time_limit)
    jobs1 = n_workers // 2
    jobs2 = n_workers - jobs1

    operators = operator_sets
    thresholds = [None] * n_workers

    with Pool(processes=n_workers) as pool:
        # Stage 0: start from scratch
        args0 = [
            (full_instance_data, ops[0], ops[1], None, None, None, None, timer, config)
            for ops in operators
        ]
        res = pool.map(run_LNS, args0)

        # Stage 1 & 2: refine around the best found so far
        for i in range(2):
            best = get_best_candidate(res)
            print(f"Current result: {timer.elapsed()} s | {best.objective}")
            timer.postpone((segment_time_limit * 3 - timer.elapsed()) / (2 - i))
            args = prepare_input(full_instance_data, operators, thresholds, best, res, jobs1, jobs2, timer, config)
            res = pool.map(run_LNS, args)

    best_entry = min(res, key=lambda r: r['candidate'].objective)
    print(f"Final result: {timer.elapsed()} s | {best_entry['candidate'].objective}")
    return best_entry['candidate'], best_entry['time_to_best']


def runner(full_instance_data: FullInstanceData, operator_sets, config):
    total_time = 300.0
    n_workers = 6
    segment_time_limit = calculate_segment_time_limit(total_time)
    sol, time_to_best = run_multistart_LNS(full_instance_data, segment_time_limit, n_workers, operator_sets, config)
    return sol.objective, time_to_best


def ablation_study(full_instance_data: FullInstanceData, instance_name: str, total_time=300.0, n_workers=6, config=None, csv_file='experiment_results/results.csv'):
    if config is None:
        config = {
            'destroy_percentage_min': 0.1,
            'destroy_percentage_max': 0.3,
            'repair_probability': 0.2,
            'repair_candidates_min': 3,
            'repair_candidates_max': 10,
            'population_size_min': 3,
            'population_size_max': 6,
            'population_threshold': 0.5,
        }
    all_destroyers = [ls_destruct_construct, destruct_construct, pop_based_construct]
    all_preprocessors = [clean_up_construct, clean_up2_construct]
    ablation_configs = [
        ("none", all_destroyers, all_preprocessors),
        ("ls_destruct_construct", [destruct_construct, pop_based_construct], all_preprocessors),
        ("destruct_construct", [ls_destruct_construct, pop_based_construct], all_preprocessors),
        ("pop_based_construct", [ls_destruct_construct, destruct_construct], all_preprocessors),
        ("clean_up_construct", all_destroyers, [clean_up2_construct]),
        ("clean_up2_construct", all_destroyers, [clean_up_construct]),
    ]
    for excluded_op, destroyers, preprocessors in ablation_configs:
        jobs1 = n_workers // 2
        jobs2 = n_workers - jobs1
        operator_sets = [
            [random.sample(destroyers, k=min(len(destroyers), 3)), random.sample(preprocessors, k=min(len(preprocessors), 2))]
            for _ in range(jobs1)
        ] + [
            [random.sample(destroyers, k=random.randint(1, min(len(destroyers), 3))),
             random.sample(preprocessors, k=random.randint(1, min(len(preprocessors), 2)))]
            for _ in range(jobs2)
        ]
        for _ in range(5):
            sol, time_to_best = runner(full_instance_data, operator_sets, config)
            penalty, graph_error, route_diff = sol.objective
            with open(csv_file, 'a', newline='') as f:
                writer = csv.writer(f)
                if not os.path.exists(csv_file) or os.stat(csv_file).st_size == 0:
                    writer.writerow(['instance', 'excluded operator', 'penalty', 'graph_error', 'route_diff', 'time to best'])
                writer.writerow([instance_name, excluded_op, penalty, graph_error, route_diff, time_to_best])


def tune_lns_config(full_instance_data: FullInstanceData, instance_name: str, time_limit: float = 300.0):
    def objective(trial):
        config = {
            'destroy_percentage_min': trial.suggest_float('destroy_percentage_min', 0.05, 0.5),
            'destroy_percentage_max': trial.suggest_float('destroy_percentage_max', 0.1, 0.8),
            'repair_probability': trial.suggest_float('repair_probability', 0.1, 0.9),
            'repair_candidates_min': trial.suggest_int('repair_candidates_min', 1, 10),
            'repair_candidates_max': trial.suggest_int('repair_candidates_max', 5, 20),
            'population_size_min': trial.suggest_int('population_size_min', 1, 10),
            'population_size_max': trial.suggest_int('population_size_max', 3, 15),
            'population_threshold': trial.suggest_float('population_threshold', 0.1, 0.9),
        }
        destroyers = [ls_destruct_construct, destruct_construct, pop_based_construct]
        preprocessors = [clean_up_construct, clean_up2_construct]
        n_workers = 6
        jobs1 = n_workers // 2
        jobs2 = n_workers - jobs1
        operator_sets = [
            [random.sample(destroyers, k=min(len(destroyers), 3)), random.sample(preprocessors, k=min(len(preprocessors), 2))]
            for _ in range(jobs1)
        ] + [
            [random.sample(destroyers, k=random.randint(1, min(len(destroyers), 3))),
             random.sample(preprocessors, k=random.randint(1, min(len(preprocessors), 2)))]
            for _ in range(jobs2)
        ]
        segment_time_limit = calculate_segment_time_limit(time_limit)
        sol, time_to_best = run_multistart_LNS(full_instance_data, segment_time_limit, n_workers, operator_sets, config)
        penalty, graph_error, route_diff = sol.objective
        return graph_error * 300 + time_to_best

    study = optuna.create_study(study_name=instance_name, storage=f"sqlite:///{instance_name}.db")
    study.optimize(objective, n_trials=50)
    return study.best_params


def main():
    total_time_limit = 30.0
    n_workers = max(1, (cpu_count() or 1) - 1)
    config = {
        'destroy_percentage_min': 0.1,
        'destroy_percentage_max': 0.3,
        'repair_probability': 0.2,
        'repair_candidates_min': 3,
        'repair_candidates_max': 10,
        'population_size_min': 3,
        'population_size_max': 6,
        'population_threshold': 0.5,
    }
    jobs1 = n_workers // 2
    jobs2 = n_workers - jobs1
    destroyers = [ls_destruct_construct, destruct_construct, pop_based_construct]
    preprocessors = [clean_up_construct, clean_up2_construct]
    operator_sets = [
                    [random.sample(destroyers, k=3), random.sample(preprocessors, k=2)]
                    for _ in range(jobs1)
                ] + [
                    [random.sample(destroyers, k=random.randint(1, 3)),
                     random.sample(preprocessors, k=random.randint(1, 2))]
                    for _ in range(jobs2)
                ]
    res_list = []
    wall_clocks = []
    times = []

    for instance_id in range(1, 6):
        print(f"→ Running instance {instance_id} …")
        t0 = time.monotonic()
        full_instance_data = data.read_instance2(4, instance_id)
        segment_time_limit = calculate_segment_time_limit(total_time_limit - (time.monotonic() - t0))
        sol, time_to_best = run_multistart_LNS(full_instance_data, segment_time_limit, n_workers, operator_sets, config)
        dur = time.monotonic() - t0
        print(f"    • Best objective={sol.objective}   (wall-clock {dur:.1f}s, time_to_best {time_to_best:.2f}s)")
        res_list.append(sol)
        wall_clocks.append(dur)
        times.append(time_to_best)

    print("\nSummary:")
    for idx, (sol, dur, time_to_best) in enumerate(zip(res_list, wall_clocks, times), start=1):
        print(f"Instance {idx}: objective={sol.objective} — wall-clock {dur:.1f}s, time_to_best {time_to_best:.2f}s")


if __name__ == "__main__":
    main()
