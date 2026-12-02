"""Offline regression for human task inputs across reviews and revisions.

Scripted replies exercise real host claim, persistence, tools and source
preservation. They do not prove natural-model or human acceptance.
"""
from copy import deepcopy
import json

import test_member_task_supplement_continuation as chain

contract = chain.contract
harness = contract.harness
LATER_FEEDBACK = "本次只将说明标题改为『整理后的活动说明』；保留所选版本已确认的其他要求。"


def test_earlier_revision_feedback_survives_an_intervening_review_and_further_revision(harness, monkeypatch):
    h = harness
    assert "800" not in LATER_FEEDBACK and "900" not in LATER_FEEDBACK
    f = chain.seed(h, monkeypatch)
    pid = f['pid']
    original_saved = chain.preserved(h, pid, [f['source_id'], f['other_id']])

    checked, _, _ = chain.create(h, f, f['source_id'], 'review', f['checker'], 'fifth-hop-first-check')
    first_payload = chain.run_followup(h, f, checked, 'fifth-hop-first-check')
    checked_saved = chain.preserved(h, pid, [checked])
    revised, _, _ = chain.create(h, f, checked, 'revision', f['author'],
                                'fifth-hop-first-revision', chain.CURRENT_FEEDBACK)
    contract.restart(h)
    revision_payload = chain.run_followup(h, f, revised, 'fifth-hop-first-revision')
    revised_saved = chain.preserved(h, pid, [revised])
    checked_again, _, _ = chain.create(h, f, revised, 'review', f['checker'], 'fifth-hop-second-check')
    contract.restart(h)
    review_payload = chain.run_followup(h, f, checked_again, 'fifth-hop-second-check')

    # These are runtime prerequisites, never imported historical PASS results.
    # If the earlier quote-carry still fails, this case has not reached its new
    # feedback target and must not be reported as a fifth-hop feedback RED.
    for label, payload in [('FIRST', first_payload), ('REVISION', revision_payload), ('REVIEW', review_payload)]:
        chain.assert_original_quote(payload, f, 'PREREQUISITE_' + label)
    assert chain.CURRENT_FEEDBACK in revision_payload and chain.CURRENT_FEEDBACK in review_payload, (
        'HARNESS_PRIOR_FEEDBACK_PATH_NOT_REACHED'
    )
    assert chain.CURRENT_FEEDBACK not in first_payload, 'HARNESS_FUTURE_FEEDBACK_LEAKED_BACKWARDS'
    before = contract.project(h, pid)
    assert before.task(revised).instructions == chain.CURRENT_FEEDBACK
    assert before.task(checked).instructions == before.task(checked_again).instructions == ''
    checked_again_saved = chain.preserved(h, pid, [checked_again])
    chain.note(h, 'fifth_hop_prerequisites_completed', tasks=[before.task(t).to_dict()
               for t in (f['source_id'], checked, revised, checked_again)])

    further, body, _ = chain.create(h, f, checked_again, 'revision', f['author'],
                                   'fifth-hop-further-revision', LATER_FEEDBACK)
    assert body['feedback'] == LATER_FEEDBACK and chain.CURRENT_FEEDBACK not in json.dumps(body, ensure_ascii=False)
    old_contact = deepcopy(h['manager'].session_store.load(f['contact']['sid']).messages)
    # New task/attempt plus a cold manager/provider prevents cached earlier task
    # messages from masquerading as persistence of the selected version's goal.
    contract.restart(h)
    further_payload = chain.run_followup(h, f, further, 'fifth-hop-further-revision')
    for saved in (original_saved, checked_saved, revised_saved, checked_again_saved):
        chain.assert_preserved(h, pid, saved)
    assert h['manager'].session_store.load(f['contact']['sid']).messages == old_contact == f['contact_history']
    fresh = contract.project(h, pid)
    assert fresh.task(further).instructions == LATER_FEEDBACK
    assert fresh.task(further).followup['source_task_id'] == checked_again
    assert fresh.task(further).followup['source_attempt'] == fresh.task(checked_again).report['attempt']
    assert LATER_FEEDBACK in further_payload, 'HARNESS_CURRENT_FURTHER_FEEDBACK_NOT_REACHED'
    chain.assert_original_quote(further_payload, f, 'FIFTH_HOP')
    # The registered reports and source snapshots are deliberately neutral.
    # A model's summary echo cannot supply the expected earlier human feedback.
    for tid in (f['source_id'], checked, revised, checked_again, further):
        assert chain.CURRENT_FEEDBACK not in json.dumps(fresh.task(tid).report, ensure_ascii=False)
    chain.note(h, 'fifth_hop_completed_before_new_target_assertion',
               further_payload=further_payload, further_task=fresh.task(further).to_dict(),
               original_human_feedback_task=fresh.task(revised).to_dict())
    assert chain.CURRENT_FEEDBACK in further_payload, 'TARGET_EARLIER_REVISION_FEEDBACK_LOST_AFTER_REVIEW'
    chain.note(h, 'fifth_hop_feedback_target_passed')
