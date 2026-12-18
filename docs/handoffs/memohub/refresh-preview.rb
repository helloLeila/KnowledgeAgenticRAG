require 'cgi'
require 'erb'
require 'yaml'

# 本地预览只读取项目总结和清单中的文件，新增链接不能自动扩大范围。
root = 'obsidian-demo/Projects/memohub'
allowed = %w[
  Tasks/summary/current Tasks/handoff/current
  01-项目规则/项目记忆 01-项目规则/数据隔离 01-项目规则/上下文恢复 01-项目规则/记忆质量
  02-系统设计/原生界面 02-系统设计/工具分工
  03-同步与多机/项目同步边界 03-同步与多机/云端读取
  03-同步与多机/同步间隔 03-同步与多机/多机写入
  04-验证/验证进度 04-验证/用量控制
  99-历史方案/短间隔草案
]

# 输入项目内的笔记名，返回标题、正文和本地路径。路径、归属或状态异常时停止导出。
read_note = lambda do |name|
  raise '清单外笔记' unless name == 'PROJECT' || allowed.include?(name)
  relative = "#{root}/#{name}.md"
  path = File.join(__dir__, relative)
  raise "路径异常 #{name}" unless File.realpath(path) == path
  _, header, text = File.read(path).split(/^---$/, 3)
  meta = YAML.safe_load(header, [Time])
  raise "项目不匹配 #{name}" unless meta.fetch('project_id') == 'memohub'
  raise "请核对笔记状态 #{name}" unless %w[active candidate superseded].include?(meta['status'])
  if name == 'PROJECT'
    raise '无有效项目总结' unless meta['kind'] == 'project' && meta['status'] == 'active'
  end
  title = meta.fetch('title')
  { title: title, body: text.strip.delete_prefix("# #{title}\n").strip, path: relative, status: meta['status'] }
end

project = read_note.call('PROJECT')
intro, *parts = project[:body].split(/^## /)
seen = []
sections = parts.map do |part|
  heading, content = part.strip.split("\n\n", 2)
  text, links = content.split("\n\n- ", 2)
  notes = links.to_s.split("\n- ").map do |link|
    match = link.match(/\A\[\[Projects\/memohub\/([^|\]]+)\|([^\]]+)\]\]\z/)
    raise "请检查链接 #{heading}" unless match
    name, label = match.captures
    note = read_note.call(name)
    seen << name
    # 不把未定提议、旧方案放进当前要求。
    expected = { 'candidate' => '需要你决定的问题', 'superseded' => '之前讨论过的方案' }
    section = expected[note[:status]]
    raise "请核对笔记所属段落 #{name}" if section && !heading.end_with?(section)
    body = note[:body].split("\n\n[[", 2).first
    note.merge(label: label, paragraphs: body.split("\n\n"))
  end
  { heading: heading, paragraphs: text.split("\n\n"), notes: notes }
end
raise '项目总结与笔记清单不一致' unless seen.sort == allowed.sort

template = ERB.new(File.read(File.join(__dir__, 'preview.erb')), trim_mode: '-')
html = template.result_with_hash(project: project, intro: intro.strip, sections: sections)
page = File.join(__dir__, 'preview.html')
File.write(page, html) unless File.exist?(page) && File.read(page) == html
