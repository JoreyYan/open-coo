"""Expose existing COO business operations without starting its agent or scheduler.

The binding belongs to a trusted single-user development profile. Model arguments
cannot select an actor, roles, conversation, or message delivery permission.
"""

from copy import deepcopy
from pathlib import Path
import json
import sys

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import agent as coo_agent
import identity


_BINDING_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['email', 'name', 'roles', 'surface', 'allow_send'],
    'properties': {
        'email': {'type': 'string', 'pattern': r'^(?:|\S+@\S+\.\S+)$'},
        'feishu_open_id': {'type': 'string', 'pattern': r'^ou[_-][A-Za-z0-9_-]+$'},
        'name': {'type': 'string', 'minLength': 1, 'pattern': r'\S'},
        'roles': {'type': 'array', 'items': {'type': 'string', 'minLength': 1},
                  'uniqueItems': True},
        'surface': {'enum': ['erp', 'feishu']},
        'allow_send': {'type': 'boolean'},
        'chat_id': {'type': 'string', 'minLength': 1},
        'source_message_id': {'type': 'string', 'pattern': r'^om_[A-Za-z0-9_-]+$'},
    },
}


class DirectoryActor(identity.Actor):
    """A member verified by Feishu open_id is identified even without an email."""

    @property
    def anonymous(self):
        """Directory membership is established by the trusted native plugin."""
        return False


class BusinessTools:
    """One operator-bound tool executor; callers serialize calls in this process."""

    def __init__(self, binding, *, source_message=None, source_session_id=None, erp_write_context=None, progress_document=None):
        """Validate an operator-owned binding and snapshot tool input schemas."""
        Draft202012Validator(_BINDING_SCHEMA).validate(binding)
        if binding['surface'] == 'erp' and binding['allow_send']:
            raise ValueError('ERP bindings cannot enable group sending')
        if not binding['email'] and not (binding['surface'] == 'feishu' and binding.get('feishu_open_id')):
            raise ValueError('An email or verified Feishu identity is required')
        if binding['surface'] == 'feishu' and not binding.get('chat_id') and not (
                binding.get('feishu_open_id') and not binding['allow_send']):
            raise ValueError('Feishu bindings require chat_id')
        actor_class = DirectoryActor if binding.get('feishu_open_id') else identity.Actor
        self.actor = actor_class(
            email=binding['email'].strip().lower(), name=binding['name'].strip(),
            roles=frozenset(binding['roles']), surface=binding['surface'],
            trace='soai-dsh:' + (binding.get('feishu_open_id') or 'erp'),
        )
        self._context = {
            'actor': self.actor, 'surface': self.actor.surface,
            'allow_send': binding['allow_send'], 'chat_id': binding.get('chat_id'),
            'source_message_id': binding.get('source_message_id'),
        }
        if source_message is not None and not isinstance(source_message, str):
            raise ValueError('Source message must be text')
        if source_session_id is not None and (not isinstance(source_session_id, str)
                or not 1 <= len(source_session_id) <= 160 or any(c in source_session_id for c in '\x00\r\n')):
            raise ValueError('Source session must be a bounded identifier')
        self._source_message = source_message
        self._context.update(source_message=source_message, source_session_id=source_session_id)
        if progress_document is not None:
            self._context['progress_document'] = progress_document
        if erp_write_context is not None:
            # This context is supplied only by trusted worker IPC, not by tool arguments or incoming headers.
            self._context.update(erp_write_context)
        self._tools = {}
        for definition in coo_agent.TOOLS:
            schema = deepcopy(definition['input_schema'])
            schema['additionalProperties'] = False
            Draft202012Validator.check_schema(schema)
            self._tools[definition['name']] = {
                'name': definition['name'], 'description': definition['description'],
                'inputSchema': schema,
            }

    @classmethod
    def from_file(cls, path):
        """Read a trusted binding without loading .env or starting Flask."""
        return cls(json.loads(Path(path).read_text(encoding='utf-8-sig')))

    def catalog(self):
        """Return detached tool definitions, including permitted write operations."""
        return deepcopy(list(self._tools.values()))

    def execute(self, name, arguments):
        """Validate model JSON and run the existing policy and business executor."""
        tool = self._tools.get(name)
        if tool is None:
            raise ValueError('Unknown business tool: ' + name)
        Draft202012Validator(tool['inputSchema']).validate(arguments)
        if name == 'report_task_progress' and 'document_evidence' not in arguments:
            if self._source_message is None:
                raise ValueError('登记进展需要入口绑定当前用户原文，请从飞书或 ERP 会话汇报')
            for field in ('note', 'waiting_on'):
                value = arguments.get(field, '').strip()
                if value and value not in self._source_message:
                    raise ValueError('进展和等待对象必须引用本次用户原话；纪要进展请先读取分享的文档，再提交 document_evidence 与该段原文')
        if name == 'ensure_quality_issue':
            if arguments['source_message_id'] != self._context.get('source_message_id') and (
                    not self._source_message or arguments['source_message_id'] not in self._source_message):
                raise ValueError('只能处理当前入口已绑定的原群开单来源消息')
        if name == 'submit_subitem_application' and self.actor.surface == 'feishu':
            source_id = arguments.get('source_message_id') or self._context.get('source_message_id')
            if source_id != self._context.get('source_message_id') and (
                    not self._source_message or source_id not in self._source_message):
                raise ValueError('子件申请来源必须是当前入口已绑定或上下文明确引用的原消息')
        previous = identity.current()
        identity.set_current(self.actor)
        try:
            return coo_agent.run_tool(name, arguments, dict(self._context))
        finally:
            identity.set_current(previous)
