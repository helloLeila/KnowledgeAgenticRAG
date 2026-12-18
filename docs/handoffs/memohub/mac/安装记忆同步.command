#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
reader="$HOME/.local/bin/memohub-pull"
if [[ ! -x "$reader" ]]; then
    print '请先安装 MemoHub 并绑定记忆库。'
    exit 1
fi
interpreter=$(head -n 1 "$reader" | cut -c 3- | cut -d ' ' -f 1)
"$interpreter" -B install.py --upgrade --obsidian
print '已开启每小时自动拉取。请重启 Obsidian，在共享库的「设置 → 第三方插件」中启用 MemoHub。'
print '点击左侧云朵按钮即可立即拉取。'
