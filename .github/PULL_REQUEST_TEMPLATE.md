## 这个 PR 解决什么

<!-- 关联 issue，说明动机。不要复述 diff。 -->

Closes #

## 改动性质

- [ ] 修 bug
- [ ] 新能力
- [ ] 重构（行为不变）
- [ ] 文档 / 测试

## 验证

- [ ] 新测试先在旧实现上失败，再在改动后通过
- [ ] `pytest -q --basetemp=/tmp/ce_pytest -p no:cacheprovider` 全绿
- [ ] `ruff check .` 与 `ruff format --check .` 全绿
- [ ] 若改动涉及锚点 / 单元切分：用至少一个真实仓库跑过 `review`，人工确认锚点没有漂移

## 影响面

<!-- 会不会改变现有 run 账本的读取、报告格式、MCP 工具契约？会不会让旧版缓存失效？ -->
