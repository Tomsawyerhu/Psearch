#!/bin/bash
export JAVA_HOME="/usr/lib/jvm/java-8-openjdk-amd64"
export PATH="$JAVA_HOME/bin:$PATH"
export PATH="/usr/local/bin:$PATH"  # Default Homebrew path
# Or on an M1/M2 Mac:
export PATH="/opt/homebrew/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MODEL="gpt-3.5-turbo"

python "$ROOT_DIR/vul4j_mcts.py" \
    --policy_model "$MODEL" \
    --reward_model "$MODEL" \
    --max_rollout 16 \
    --max_expansion 3 \
    --exploration_constant 0.7 \
    --output_file "vul4j_result.jsonl"
