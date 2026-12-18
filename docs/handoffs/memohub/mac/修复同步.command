#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
reader="$HOME/.local/bin/memohub-pull"
[[ -x "$reader" && ! -L "$reader" ]] || { print '请先安装 MemoHub 后台。'; exit 1; }
interpreter=$(head -n 1 "$reader" | cut -c 3- | cut -d ' ' -f 1)
"$interpreter" -B install.py --upgrade --obsidian
print '正在核验 Git 拉取和原有记忆，请稍候。'
"$reader" refresh --progress
print 'MemoHub 0.3.0 已安装。请按 Command + Q 退出 Obsidian 后重新打开 Shared。'
