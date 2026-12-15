"""Optional hard submission cap; legacy workflows keep their existing semantics."""
from decimal import Decimal


def reserve_points(db, owner, run_id, request_id, points, limit, error):
    points, limit = Decimal(str(points)), Decimal(str(limit))
    if not points.is_finite() or points < 0 or not limit.is_finite() or limit <= 0:
        raise error(409, 'invalid_quote', '当前积分报价无效，请稍后重试')
    old = db.execute('SELECT points FROM workflow_budget_reservations WHERE user_id=? AND run_id=? AND request_id=?', (owner, run_id, request_id)).fetchone()
    if old:
        if Decimal(old[0]) != points:
            raise error(409, 'quote_changed', '原报价已变化，请重新确认')
        return
    total = sum((Decimal(row[0]) for row in db.execute('SELECT points FROM workflow_budget_reservations WHERE user_id=? AND run_id=?', (owner, run_id))), Decimal(0))
    if total + points > limit:
        raise error(409, 'submission_limit_exceeded', '本次提交所需积分超过单条上限，已停止后续付费提交，请在工作台处理')
    db.execute('INSERT INTO workflow_budget_reservations VALUES(?,?,?,?)', (owner, run_id, request_id, str(points)))
