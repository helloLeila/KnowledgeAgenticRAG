# tongtong 项目规则

## 验收命令
cd /Users/leila/Documents/coding/tongtong && make test-backend
不许 -k / -x / --deselect / --ignore / --lf，不许只跑单文件就说完成。

## 禁令
- 不许 pip / npm install、docker、启动服务、联网
- 不许任何 git 写操作（add / commit / stash / checkout / reset / clean / push）
- 不许写 backend/data/ 和 volumes/，测试只用 tmp_path
- 不许改 README.md 和 docs/（docs/handoffs/ 除外）
- 不许新增 skip / skipif / xfail，不许注释掉用例，不许把断言改成恒真
- 不许改 pytest.ini 的 addopts，不许改 conftest 的 autouse fixture 绕过失败
- 不许顺手重构、格式化、补注释、加需求外的功能

## 注释
新增函数/类写中文 docstring（输入、输出、失败语义）。
状态流转、幂等、权限、重试降级、外部兜底，写「为什么」的行内注释。
不许写「这是一个函数」，不许给老代码补注释。TODO 要登记在回执里。
