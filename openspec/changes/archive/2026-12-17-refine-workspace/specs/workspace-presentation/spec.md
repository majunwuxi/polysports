# Spec Delta
## Purpose
让交易者快速定位比赛和待办。
## ADDED Requirements
### Requirement: 工作台层次
工作台 SHALL 在桌面和手机使用统一的品牌、导航和数字排版，主页展示关注和待办数量。
#### Scenario: 查看总览
- **WHEN** 总览加载成功
- **THEN** 数量取自现有接口，用户能进入赛事和交易页
### Requirement: 赛事优先
足球页 SHALL 在赛果管理详情之前呈现筛选和比赛，并保留绑定入口。
#### Scenario: 手机查看足球
- **WHEN** 用户打开足球赛事
- **THEN** 可直接筛选比赛并跳转到绑定区域，页面无横向溢出
