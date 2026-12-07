"""The model can register board categories and update only its existing responsibilities."""
from unittest.mock import patch
import unittest
from jsonschema import ValidationError
from business import BusinessTools, coo_agent

BINDING = {'email': 'operator@example.invalid', 'name': '验收人员', 'roles': [],
           'surface': 'erp', 'allow_send': False}
ARGS = {'task_no': 'T-20261019-014', 'scope_kind': 'product',
        'product_code': 'ZZ-H2500011', 'category': 'rd'}


class TaskAssignmentTests(unittest.TestCase):
    def test_non_owner_cannot_update_another_person_but_admin_can(self):
        task = {'task_no': ARGS['task_no'], 'owner': '别的同事'}
        with patch.object(coo_agent.erp, 'tasks', return_value=[task]), \
                patch.object(coo_agent.erp, 'task_assignment', return_value={'success': True}) as write:
            self.assertIn('error', BusinessTools(BINDING).execute('update_task_assignment', ARGS))
            write.assert_not_called()
            self.assertTrue(BusinessTools({**BINDING, 'roles': ['admin']}).execute('update_task_assignment', ARGS)['success'])

    def test_new_model_tasks_require_scope_and_business_category(self):
        with patch.object(coo_agent.erp, 'task_add') as write:
            with self.assertRaises(ValidationError):
                BusinessTools(BINDING).execute('add_task', {'title': '测试事项', 'status': 'open'})
            write.assert_not_called()
            write.return_value = {'item': {'task_no': 'T-1'}}
            self.assertEqual(BusinessTools(BINDING).execute('add_task', {
                'title': '制作治具', 'status': 'open', 'dept': 'production',
                'scope_kind': 'product', 'product_code': 'ZZ-H2500011'})['task_no'], 'T-1')
            self.assertEqual(write.call_args.kwargs['scope_kind'], 'product')
            self.assertEqual(write.call_args.kwargs['dept'], 'production')

    def test_board_and_erp_share_category_ids_and_chat_registration_wins_over_keywords(self):
        from pathlib import Path
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
        from coo_tasks import CATEGORIES
        self.assertEqual(CATEGORIES, coo_agent.task_board.CATEGORIES)
        category, inferred = coo_agent.task_board.category_of('erp', {
            'source': 'chat', 'title': '采购模组', 'dept': 'rd',
            'detail': '归属产品料号：ZZ-H2500011\n采购模组验证'})
        self.assertEqual((category, inferred), ('rd', False))


if __name__ == '__main__':
    unittest.main()
