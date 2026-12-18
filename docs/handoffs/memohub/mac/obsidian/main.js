// MemoHub desktop refresh
const {Plugin, Notice, Modal, Setting, Menu} = require('obsidian');
const {execFile} = require('child_process');
const {homedir} = require('os');
const {join} = require('path');

module.exports = class MemoHub extends Plugin {
    onload() {
        const sync = () => this.refresh('sync');
        const pull = () => this.refresh('refresh');
        const ribbon = this.addRibbonIcon('refresh-cw', '同步记忆', sync);
        const policy = () => {
            const path = this.app.workspace.getActiveFile()?.path || '';
            const project = /^Projects\/([a-z][a-z0-9-]{0,47})\//.exec(path)?.[1];
            if (!project || project === 'private') {
                new Notice('请先打开要同步的项目里的一篇笔记。');
                return;
            }
            const dialog = new Modal(this.app);
            dialog.contentEl.createEl('h3', {text: project});
            dialog.contentEl.createEl('p', {text: '开启后，这个项目的 MemoHub 长文和旧版本会上传到绑定的私有记忆库，之后每小时同步。关闭后，已上传的版本仍会保留。'});
            new Setting(dialog.contentEl)
                .addButton(b => b.setButtonText('关闭长文同步').onClick(() => {
                    dialog.close();
                    this.syncProject(project, false);
                }))
                .addButton(b => b.setButtonText('开启并立即同步').setCta().onClick(() => {
                    dialog.close();
                    this.syncProject(project, true);
                }));
            dialog.open();
        };
        const actions = [['sync', '同步记忆', 'refresh-cw', sync],
            ['refresh', '仅拉取云端更新', 'cloud-download', pull],
            ['policy', '当前项目长文同步设置', 'settings', policy]];
        for (const [id, name, , callback] of actions) this.addCommand({id, name, callback});
        this.registerDomEvent(ribbon, 'contextmenu', event => {
            event.preventDefault();
            const menu = new Menu();
            for (const [, label, icon, callback] of actions) {
                menu.addItem(item => item.setTitle(label).setIcon(icon).onClick(callback));
            }
            menu.showAtMouseEvent(event);
        });
    }

    async syncProject(project, enable) {
        if (this.busy) return new Notice('上次同步还在进行中。');
        this.busy = true;
        const pending = new Notice(`正在处理 ${project}…`, 0);
        const run = action => require('util').promisify(execFile)(join(homedir(), '.local/bin/memohub-pull'),
            [action, '--project', project], {cwd: homedir(), timeout: 600000,
                env: {...process.env, PATH: join(homedir(), '.local/bin') + ':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'}});
        try {
            await run(enable ? 'details-on' : 'details-off');
            if (!enable) return new Notice(`${project} 已关闭长文同步`);
            const report = JSON.parse((await run('details-sync')).stdout);
            new Notice(`${project} 长文：上传 ${report.uploaded} 个版本，下载 ${report.downloaded} 个版本。任务摘要不在此范围。`);
        } catch (error) {
            new Notice(error.code === 2 ? '两边都改过同一篇笔记，已暂停本次同步。' : '操作未完成，请检查网络和项目绑定。');
        } finally {
            this.busy = false;
            pending.hide();
        }
    }

    refresh(action) {
        if (this.busy) {
            if (this.showProgress) this.showProgress();
            else new Notice('正在同步长文，请稍候。');
            return;
        }
        this.busy = true;
        const verb = action === 'sync' ? '同步' : '拉取';
        let stage = '等待同步程序响应';
        let buffer = '';
        const started = Date.now();
        let pending, bar, title, description, elapsed, details;
        let progress = null;
        const history = [];
        const render = () => {
            const seconds = Math.floor((Date.now() - started) / 1000);
            title.textContent = progress === null ? '正在' + verb + '…' : '正在' + verb + ' · ' + progress + '%';
            if (progress !== null) bar.value = progress;
            description.textContent = stage;
            elapsed.textContent = '已用 ' + seconds + ' 秒';
            details.textContent = history.join('\n');
        };
        this.showProgress = () => {
            pending?.hide();
            const fragment = document.createDocumentFragment();
            const panel = fragment.createDiv();
            panel.style.minWidth = '220px';
            panel.addEventListener('click', event => event.stopPropagation());
            title = panel.createEl('strong');
            bar = panel.createEl('progress');
            bar.max = 100;
            bar.style.cssText = 'display:block;width:100%;margin:8px 0;';
            description = panel.createDiv();
            description.style.whiteSpace = 'pre-line';
            elapsed = panel.createEl('small');
            const toggle = panel.createEl('button', {text: '查看进度'});
            toggle.style.marginLeft = '14px';
            details = panel.createDiv();
            details.style.cssText = 'white-space:pre-line;max-height:160px;overflow:auto;margin-top:6px';
            details.hidden = true;
            toggle.onclick = () => {
                details.hidden = !details.hidden;
                toggle.textContent = details.hidden ? '查看进度' : '收起';
            };
            render();
            pending = new Notice(fragment, 0);
        };
        this.showProgress();
        const clock = setInterval(render, 1000);
        const bin = join(homedir(), '.local/bin/memohub-pull');
        const child = execFile(bin, [action, '--progress'], {cwd: homedir(), timeout: 600000,
            env: {...process.env, PATH: join(homedir(), '.local/bin') + ':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'}
        }, (error, output) => {
            clearInterval(clock);
            this.showProgress = null;
            this.busy = false;
            pending.hide();
            try {
                const result = JSON.parse(output);
                if (!result.project) {
                    new Notice('未读取到主项目，请检查 MemoHub 的项目绑定和拉取权限。');
                    return;
                }
                if (result.project.reason === 'version') {
                    new Notice('无法核对云端版本，已保留上次同步进度。请稍后重试。', 8000);
                    return;
                }
                const changes = [], issues = [], local = [];
                let uploaded = 0, downloaded = 0;
                for (const [key, row] of Object.entries(result)) {
                    if (key === 'projects' && row.state !== 'current') {
                        if (!row.failed) issues.push('无法读取新项目列表');
                        for (const [name, reason] of Object.entries(row.failed || {})) {
                            const why = {invalid_summary: '项目摘要未通过校验', missing_goal: '缺少项目目标'};
                            issues.push(name + '：' + (why[reason] || '项目页暂时无法读取'));
                        }
                        continue;
                    }
                    const label = key.replace(':project', '').replace(':task/', ' / ')
                        .replace(':details', ' 长文').replace('task/', '').replace(/^project$/, '主项目');
                    uploaded += row.uploaded || 0;
                    downloaded += (row.downloaded || 0) + Number(row.state === 'updated');
                    if (row.state === 'updated') changes.push(label);
                    if (row.downloaded) changes.push(`${label}：${row.downloaded} 个版本`);
                    if (row.state === 'local_changes') local.push(label);
                    if (!['current', 'updated', 'local_changes'].includes(row.state) || row.conflicts?.length) {
                        const reasons = {conflict: '两端修改冲突，已保留双方版本', queued: '等待上传',
                            upload_busy: '正在上传', unavailable: '暂时无法读取', local_missing: '本地文件缺失',
                            invalid_or_changed: '格式异常或同步期间发生修改'};
                        issues.push(label + '：' + (reasons[row.state] || '未确认'));
                    }
                }
                const msg = [changes.length ? `已更新：${changes.slice(0, 6).join('、')}${changes.length > 6 ? ' 等' : ''}` : '',
                    local.length ? `已保留本地修改，尚未确认上传：${local.slice(0, 5).join('、')}` : ''].filter(Boolean).join('\n');
                const warning = issues.length ? `待处理：${issues.slice(0, 5).join('、')}` : '';
                const ok = !error && !issues.length && !local.length;
                const counts = action === 'sync' ? `上传 ${uploaded} · 下载 ${downloaded}` : `仅拉取 · 下载 ${downloaded}`;
                new Notice([ok ? `100% · ${verb}完成` : `${verb}仍有待处理项`, counts, msg, warning].filter(Boolean).join('\n'), 10000);
            } catch {
                new Notice(error?.killed ? verb + '超时：' + stage : error?.code === 'ENOENT' ? '未找到 MemoHub 同步程序，请重新安装。' : verb + '中断：' + stage);
            }
        });
        child.stderr.setEncoding('utf8');
        child.stderr.on('data', chunk => {
            const lines = (buffer + chunk).split('\n');
            buffer = lines.pop();
            for (const line of lines) {
                let event;
                try { event = JSON.parse(line); } catch { continue; }
                const {done, total, label} = event;
                if (typeof label !== 'string' || !Number.isInteger(done) || !Number.isInteger(total)) continue;
                progress = total ? Math.floor(100 * done / total) : null;
                history.push(label);
                stage = total ? '已处理 ' + done + '/' + total + ' 批\n' + label : label;
                render();
            }
        });
    }
};
