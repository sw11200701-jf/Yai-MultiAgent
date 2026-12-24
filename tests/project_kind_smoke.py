"""Respect explicit draft type while keeping authorization independent."""
from app.multiagent_projects import requested_draft_kind, reusable_request


def check():
    for message, expected in [
        ('每周都要一份交接清单，我需要一位核对资料的智能体。找不到就创建私有草稿并试跑，分两步处理。材料：建立工作流。', 'agent'),
        ('请创建一个每月复核的工作流。材料：请建立助手。', 'workflow'),
        ('每周都要用，请创建一个助手。原文：把它改为工作流。', 'agent'),
        ('每月复核，希望搭建智能体或工作流。', None),
        ('每月复核，请创建草稿。材料：请创建智能体。', None),
        ('我只想讨论，先不要创建智能体。', None),
        ('需要一位专用助手，今天只分析，不要保存或试跑。', None),
        ('每周需要一份报告。请查看「工作流」。', None),
    ]:
        assert requested_draft_kind(message) == expected, message
    assert not reusable_request('本次不要新建、试跑或发布智能体。材料：每周创建工作流。')
    print('DRAFT_KIND_OK')


if __name__ == '__main__':
    check()
