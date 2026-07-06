import argparse
import copy
import json
import math
import os
import random
import tqdm
import transformers

from gpt import generate as generate_gpt, generate_patches as generate_patches_gpt
import sys
from vul4j import Vulnerability, VulnerabilityLocation, get_all_vul_with_location, vul_checkout, \
    compile_vul_and_run_test, get_failing_test_report_for_vul, get_test_class_and_method_for_vul, get_test_code_for_vul, \
    read_lines_from_file, get_vul_repo_root, validate_patch

system_prompt = 'You are an expert in Java vulnerability repair.'

single_hunk_repair_prompt = """
The following code contains a buggy hunk that has been removed.
```java
{masked_method}
```

This was the original buggy hunk which was removed by the infill location:
```java
{buggy_lines}
```

Test failure:
```
{test_failure}
```

Test code:
```java
{test_code}
```

Please provide the correct hunk at the infill location.

"""

single_hunk_reward_prompt = """
The following code contains a buggy hunk that has been removed.
```java
{masked_method}
```

This was the original buggy hunk which was removed by the infill location:
```java
{buggy_lines}
```

Here is a patch for fixing the bug:
```java
{patch}
```

The patch fails with the following errors:
```
{test_failure}
```

he patch fails with the following tests:
```java
{test_code}
```

Please provide a score between 0 and 100 for the patch, use ** to wrap your answer. For example, **50**.

"""

single_method_repair_prompt = """
The following code contains a vulnerability:
```java
{buggy_method}
```

Test failure:
```
{test_failure}
```

Test code:
```java
{test_code}
```

Please provide the correct function.
"""

single_method_reward_prompt = """
The following code contains a vulnerability:
```java
{buggy_method}
```

Here is a patch for fixing the bug:
```java
{patch}
```

The patch fails with the following errors:
```
{test_failure}
```

he patch fails with the following tests:
```java
{test_code}
```

Please provide a score between 0 and 100 for the patch, use ** to wrap your answer. For example, **50**.
"""

accepted_policy_models = ["gpt-4o-mini", "gpt-4o", "gpt-3.5-turbo", "qwen-3b", "qwen-7b", "yi-9b", "llama-3b",
                          "qwen3-max", "qwen3-coder-480b-a35b-instruct"]
model_paths = {
    "qwen-3b": "/root/autodl-tmp/Qwen2.5-Coder-3B-Instruct",
    "qwen-7b": "/mnt/data/hhc/Qwen2.5-Coder-7B-Instruct",
    "yi-9b": "/root/autodl-tmp/Yi-Coder-9B-Chat",
    "llama-3b": "/root/autodl-tmp/Llama-3.2-3B-Instruct"
}

max_expansion = 5  # Maximum number of expanded nodes
max_rollout = 16  # Maximum number of rollouts
exploration_constant = 0.7  # Exploration constant
mcts_inf = 1
policy_model = None
tokenizer = None
reward_model = None
existed_patches = {}
search_until_maxrollout = False
branch = 4
alpha = 0.8

output_file = ""
plausible_patch_dir = "./plausible"
if not os.path.exists(plausible_patch_dir):
    os.makedirs(plausible_patch_dir)


class Node:
    def __init__(self, vul: Vulnerability, vul_location: VulnerabilityLocation, test_error, test_code, new_code):
        self.vul = vul
        self.vul_location = vul_location
        self.test_error = test_error
        self.test_code = test_code
        self.new_code = new_code
        self.modifications = None
        self.num_visits = 0
        self.V = 0
        self.parent = None
        self.children = []
        self.motivation = None
        self.patches = []
        self.patch_diffs = []
        self.can_fix = False
        self.is_fully_expand = False

    def is_fully_expanded(self):
        return len(self.children) >= max_expansion or self.is_fully_expand


def get_best_child(node: Node):
    best_value = -10000
    best_nodes = []
    for child in node.children:
        node_value = child.V + exploration_constant * math.sqrt(
            2 * math.log(node.num_visits) / child.num_visits) if child.num_visits > 0 else child.V + mcts_inf
        if node_value > best_value:
            best_value = node_value
            best_nodes = [child]
        elif node_value == best_value:
            best_nodes.append(child)
    return random.choice(best_nodes)


def is_terminal(node: Node):
    return node.can_fix


def select_node(node: Node):
    while node.is_fully_expanded():
        node = get_best_child(node)
    if is_terminal(node):
        return True, node
    else:
        return False, node


def get_reward(reward_prompt):
    global reward_model, tokenizer

    if isinstance(policy_model, str):
        response = generate_gpt([{
            'role': 'user',
            'content': reward_prompt
        }], model_name=reward_model)
    else:
        # response = generate_llm(reward_model, reward_prompt)
        raise Exception('Local LLM not supported')

    score_list = response.split()
    score = 0
    for i in range(len(score_list)):
        score_list[i] = score_list[i].replace("**", "").replace(".", "").replace(",", "").strip()
        if score_list[i].isdigit():
            score = int(score_list[i])
            break

    if score < 0:
        score = 0
    if score > 100:
        score = 100
    return score / 100


def extract_patch_from_response(response):
    text = response
    if '```java' in response:
        text = response.split('```java')[-1]

    if '```' in text:
        text = text.split('```')[0]

    return text


def extract_reflection_from_response(response):
    if "```java" not in response:
        return response[:100]
        # raise Exception("No patch found in response.")
    return response.split("```java")[0]


def expand(node: Node):
    global existed_patches, policy_model, tokenizer, reward_model
    if node.is_fully_expanded():
        return node

    vul = node.vul
    vul_location = node.vul_location

    buggy_method_lines = read_lines_from_file(f'{get_vul_repo_root()}/{vul.vul_id}/{vul_location.buggy_file}',
                                              start_line=vul_location.buggy_methods_with_comment[0][0],
                                              end_line=vul_location.buggy_methods_with_comment[0][1])

    # is single_hunk?
    is_single_hunk = True
    buggy_method = None
    code_lines_after_mask = None
    buggy_lines = None
    if len(vul_location.buggy_lines) > 1:
        is_single_hunk = False
        buggy_method = (
            node.new_code if node.new_code is not None and node.new_code != '' else ''.join(buggy_method_lines))
        repair_prompt = single_method_repair_prompt.format(
            buggy_method=buggy_method,
            test_failure=node.test_error,
            test_code=node.test_code
        )
    else:
        infill_identifier = ">>>[[INFILL]]<<<"
        vul_start_line = vul_location.buggy_lines[0][0]
        if len(vul_location.buggy_lines[0]) > 1:
            vul_end_line = vul_location.buggy_lines[0][1]
        else:
            vul_end_line = vul_location.buggy_lines[0][0]
        vul_method_start_line = vul_location.buggy_methods_with_comment[0][0]

        vul_start_line_relative = vul_start_line - vul_method_start_line
        vul_end_line_relative = vul_end_line - vul_method_start_line
        code_lines_after_mask = buggy_method_lines[:vul_start_line_relative] + [
            '\n' + infill_identifier + '\n'] + buggy_method_lines[
                                               vul_end_line_relative + 1:]
        masked_lines = buggy_method_lines[vul_start_line_relative:vul_end_line_relative + 1]
        buggy_lines = (
            node.new_code if node.new_code is not None and node.new_code != '' else ''.join(masked_lines))

        repair_prompt = single_hunk_repair_prompt.format(
            masked_method=''.join(code_lines_after_mask),
            buggy_lines=buggy_lines,
            test_failure=node.test_error,
            test_code=node.test_code
        )

    print('-' * 40)
    print("Repair Prompt is:")
    print(repair_prompt + "\n")

    # we can expand several children at one time
    if isinstance(policy_model, str):
        responses = generate_patches_gpt(prompt=[{
            'role': 'user',
            'content': repair_prompt
        }], num_samples=branch, model_name=policy_model)
    else:
        # responses = generate_patches_llm(policy_model, repair_prompt, num_samples=branch)
        raise Exception('Local LLM not supported')
    existed = []
    for response in responses:

        if node.is_fully_expanded():
            # fully expanded, discard rest
            break
        patch = extract_patch_from_response(response)
        if patch in existed:
            continue
        existed.append(patch)
        print('-' * 40)
        print("Repair Response is:")
        print(response + "\n")

        # validate patch
        patch_diff, is_compile_success, is_pass, test_report, test_code = validate_patch(vul=vul,
                                                                                         vul_location=vul_location,
                                                                                         new_code=patch)

        if is_pass:
            node.can_fix = True
            node.patches.append(patch)
            node.patch_diffs.append(patch_diff)
            if not search_until_maxrollout:
                return node

        print('-' * 40)
        print(f"Patch Validation Result:{test_report}\n")

        test_error_msg = ('compile fail!' if not is_compile_success else test_report)

        son_node = Node(
            vul=copy.deepcopy(node.vul),
            vul_location=copy.deepcopy(node.vul_location),
            test_error=test_error_msg,
            test_code=test_code,
            new_code=patch
        )

        if not is_compile_success:
            reward = -1
        elif son_node.test_error == node.test_error:
            reward = 0
        else:
            if not is_single_hunk:
                reward_prompt = single_method_reward_prompt.format(
                    buggy_method=(
                        node.new_code if node.new_code is not None and node.new_code != '' else ''.join(
                            buggy_method_lines)),
                    patch=patch,
                    test_failure=test_error_msg,
                    test_code=test_code
                )
            else:
                reward_prompt = single_hunk_reward_prompt.format(
                    masked_method=''.join(code_lines_after_mask),
                    buggy_lines=buggy_lines,
                    patch=patch,
                    test_failure=test_error_msg,
                    test_code=test_code
                )
            reward = get_reward(reward_prompt)
        son_node.V = reward
        print('-' * 40)
        print(f"Reward for this patch is:\n{son_node.V}\n")

        son_node.parent = node
        node.children.append(son_node)
    # node.is_fully_expand = True
    return node


def back_propagate(node):
    while node is not None:
        node.num_visits += 1
        if node.is_fully_expanded():
            child_Vs = [child.V * child.num_visits for child in node.children]
            total_num_visits = sum([child.num_visits for child in node.children])
            if total_num_visits > 0:
                node.V = alpha * sum(child_Vs) / total_num_visits + (1 - alpha) * node.V
                print(f"Node V update to {node.V}\n")
        node = node.parent


def execute_round(root: Node, round_num):
    # execute a selection-expansion-simulation-backpropagation round
    print('-' * 40)
    print(f'Node Selecting, Round={round_num}\n')

    is_terminal_node, node = select_node(root)
    if is_terminal_node:
        print("Node is terminal, no need to expand\n")
        return False, node, root

    print("Node Selected\n")
    print(node.new_code if node.new_code is not None else node.vul.vul_id)

    print('-' * 40)
    print(f'Node Expanding, Round={round_num}\n')
    expand(node)

    print("Node Expanded\n")
    if node.can_fix:
        print("{} Plausible Patch Found\n".format(len(node.patches)))
        if search_until_maxrollout:
            with open(f"{plausible_patch_dir}/{node.vul.vul_id}_plausible.jsonl", "a") as f:
                for patch in node.patches:
                    f.write(json.dumps({"patch": patch, "rollout": round_num + 1}) + "\n")
        else:
            return True, node, root

    # skip simulating
    print('-' * 40)
    print(f'Skip Simulating, Round={round_num}\n')

    print('-' * 40)
    print(f'Backpropagating, Round={round_num}\n')
    back_propagate(node)
    return node.can_fix, node, root


def mcts_search(root: Node):
    print('-' * 40)
    print(f"Start MCTS Search for {root.vul.vul_id}\n")
    first_plausible = None
    for i in range(max_rollout):
        flag, node, root = execute_round(root, i)
        if node.can_fix:
            if first_plausible is None:
                first_plausible = node
                with open(output_file, "a") as ff:
                    ff.write(json.dumps(
                        {"vul_id": root.vul.vul_id, "eval": "PASS",
                         "patch": node.patches[0],
                         "rollout": i + 1}) + "\n")
            if not search_until_maxrollout:
                return
    if first_plausible is None:
        with open(output_file, "a") as fff:
            fff.write(json.dumps({"vul_id": root.vul.vul_id, "eval": "FAIL", "patch": "",
                                  "rollout": max_rollout}) + "\n")


def mcts_repair():
    result_list = []
    if os.path.exists(output_file):
        with open(output_file, "r") as f:
            for line in f.readlines():
                json_line = json.loads(line)
                result_list.append(json_line["vul_id"])

    vul_and_locations = get_all_vul_with_location()
    for vul, location in vul_and_locations:
        if vul.vul_id in result_list:
            continue
        try:
            vul_checkout(vul_id=vul.vul_id)
            compile_vul_and_run_test(vul_id=vul.vul_id)
            test_error = get_failing_test_report_for_vul(vul_id=vul.vul_id)
            test_class_and_methods = get_test_class_and_method_for_vul(vul_id=vul.vul_id)
            test_code = get_test_code_for_vul(test_class_and_method=test_class_and_methods, vul_id=vul.vul_id)
            node = Node(vul, location, new_code=None, test_code=test_code, test_error=test_error)
            mcts_search(node)
        except:
            continue


def parse_and_check_args():
    global policy_model, reward_model, max_rollout, max_expansion, exploration_constant, tokenizer, output_file
    parser = argparse.ArgumentParser()
    parser.add_argument('--policy_model', type=str, default='gpt-4o-mini')
    parser.add_argument('--reward_model', type=str, default='')
    parser.add_argument('--max_rollout', type=int, default=16)
    parser.add_argument('--max_expansion', type=int, default=5)
    parser.add_argument('--exploration_constant', type=float, default=0.7)
    parser.add_argument('--logger', type=str, default="")
    parser.add_argument('--output_file', type=str, default="mcts_result.jsonl")
    args = parser.parse_args()
    _policy_model = args.policy_model
    # check policy model
    if _policy_model not in accepted_policy_models:
        raise ValueError("Policy model {} not accepted".format(_policy_model))
    # check model path
    if _policy_model in model_paths.keys():
        _policy_model_path = model_paths[_policy_model]
        if not os.path.exists(_policy_model_path):
            raise ValueError("Policy model path {} not exists".format(_policy_model_path))
    else:
        _policy_model_path = None

    _reward_model = args.reward_model
    if _reward_model is not None and _reward_model != "" and _reward_model != _policy_model:
        raise ValueError("Current only support self-evaluated mode, reward model must be equal to policy model")

    _max_rollout = args.max_rollout
    if _max_rollout not in [2, 4, 8, 16, 32]:
        raise ValueError("Max rollout must be one of [2,4,8,16,32]")

    _max_expansion = args.max_expansion
    if _max_expansion < 2:
        raise ValueError("Max expansion too small, must be at least 2")
    # if _max_expansion > 3:
    #     raise ValueError("Max expansion too large, must be at most 3")

    _exploration_constant = args.exploration_constant
    if _exploration_constant < 0.5 or _exploration_constant >= 1.0:
        raise ValueError("Exploration constant must be in range [0.5, 1.0)")
    # if branch < _max_expansion:
    #     raise ValueError("Branch must be larger than max expansion")
    if alpha < 0 or alpha > 1:
        raise ValueError("Alpha must be in range [0,1]")
    _logger = args.logger
    if _logger != "":
        # set logger file
        f = open(f'{os.getcwd()}/{_logger}', 'a')
        sys.stdout = f
        sys.stderr = f
    else:
        print("Using default std as logger")
    if not args.output_file.endswith(".jsonl"):
        raise ValueError("Output file must end with .jsonl")
    else:
        output_file = args.output_file

    # init policy model
    if _policy_model_path is None:
        # api
        policy_model = _policy_model
        print(f"Using API {_policy_model}")
    # else:
    #     # local models
    #     from llm import make_model
    #     policy_model = make_model(_policy_model_path)
    #     print(f"Using local model {_policy_model}, model path {_policy_model_path}")
    #     tokenizer = transformers.AutoTokenizer.from_pretrained(_policy_model_path, use_fast=False, )

    reward_model = policy_model
    max_rollout = _max_rollout
    max_expansion = _max_expansion
    exploration_constant = _exploration_constant

    print(
        f"MCTS Parameter:\n   max_rollout={max_rollout}\n   max_expansion={max_expansion}\n   exploration_constant={exploration_constant}\n    branch={branch}\n    alpha={alpha}\n")


if __name__ == '__main__':
    parse_and_check_args()
    mcts_repair()
