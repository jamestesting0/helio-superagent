import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import argparse
import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts/helio_beta_qa.py'
LEADERBOARD = [
    {'name': 'lb_type', 'type': 3, 'required': True, 'choices': [{'name': 'Elo', 'value': 'elo'}, {'name': 'Hitrate', 'value': 'hitrate'}]},
    {'name': 'player', 'type': 6},
    {'name': 'season', 'type': 4, 'autocomplete': True},
]


def args(action, *target, **options):
    parser = argparse.ArgumentParser()
    runpy.run_path(str(SCRIPT))['add_parser'](parser.add_subparsers(dest='command'))
    argv = ['qa', action, *target]
    for key, value in options.items():
        argv += [f'--{key}', value] if not isinstance(value, list) else [x for v in value for x in (f'--{key}', v)]
    return parser.parse_args(argv)


class OptionPlanTests(unittest.TestCase):
    def setUp(self):
        self.qa = runpy.run_path(str(SCRIPT))

    def test_required_first_then_requested_optional_with_checks_by_type(self):
        plan = self.qa['option_plan'](LEADERBOARD, {'season': '13', 'lb_type': 'Hitrate', 'player': '42'})
        self.assertEqual([(s['name'], s['required'], s['check']) for s in plan],
                         [('lb_type', True, True), ('player', False, False), ('season', False, True)])

    def test_bad_requests_are_refused_before_any_input(self):
        plan = self.qa['option_plan']
        for given, message in (({}, 'missing required'), ({'lb_type': 'Hitrate', 'tier': 'x'}, 'unknown option'),
                               ({'lb_type': 'Best'}, 'must be one of'), ({'lb_type': 'Elo', 'player': 'Tergum'}, 'takes a Discord ID')):
            with self.subTest(given=given), self.assertRaisesRegex(self.qa['Refused'], message):
                plan(LEADERBOARD, given)


class WhereTests(unittest.TestCase):
    def test_parent_chain_decides_inside_outside_and_unverifiable(self):
        qa = runpy.run_path(str(SCRIPT))
        parents = {'thread': {'parent_id': 'chat'}, 'chat': {'parent_id': 'cat'}, 'other': {'parent_id': 'elsewhere'}, 'elsewhere': {}}

        def call(_token, _method, path):
            cid = path.rsplit('/', 1)[1]
            if cid == 'private':
                raise RuntimeError('Discord HTTP 403')
            return parents[cid]

        self.assertEqual(qa['where'](call, 't', ['thread', 'other', 'private'], 'cat'),
                         {'thread': 'inside', 'other': 'outside', 'private': 'unverifiable (Discord HTTP 403)'})


class ExitCodeTests(unittest.TestCase):
    def run_main(self, namespace, home, **patches):
        qa = runpy.run_path(str(SCRIPT))
        main = qa['main']
        for name, value in patches.items():
            main.__globals__[name] = value
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict('os.environ', {'HELIO_TEST_CHANNEL': '100', 'HELIO_TEST_CATEGORY': 'cat', 'HELIO_ADMIN_GUILD': '1'}):
            code = main(namespace, home=home)
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_no_session_and_bad_arguments_refuse_with_exit_2(self):
        with tempfile.TemporaryDirectory() as home:
            code, out = self.run_main(args('read'), Path(home))
            self.assertEqual((code, out['state']), (2, 'refused'))
            code, out = self.run_main(args('run', 'leaderboard', opt=['lb_type']), Path(home))
            self.assertEqual((code, out['error']), (2, '--opt takes name=value'))

    def test_a_person_holding_the_tab_stops_the_call_before_any_input(self):
        with tempfile.TemporaryDirectory() as home:
            state = Path(home) / '.dori/elobot/state'
            state.mkdir(parents=True)
            (state / 'beta-qa-sessions.json').write_text(json.dumps({'qa-a': {'session': 's1', 'channel': '100'}}))
            calls = []

            def bsk(*argv, timeout=60):
                calls.append(argv[:2])
                return {'state': {'mode': 'ready', 'editing': True}, 'context_id': 'c'}

            code, out = self.run_main(args('click', message='9', button='Next'), Path(home), _bsk_once=bsk,
                                      require_beta_message=lambda *_a: None)
            self.assertEqual((code, out['state']), (4, 'humanhold'))
            self.assertEqual(calls, [('cooperate', 'sync')])

    def test_an_unanswered_input_is_uncertain_and_never_repeated(self):
        with tempfile.TemporaryDirectory() as home:
            state = Path(home) / '.dori/elobot/state'
            state.mkdir(parents=True)
            (state / 'beta-qa-sessions.json').write_text(json.dumps({'qa-a': {'session': 's1', 'channel': '100'}}))
            clicks = []

            def bsk(*argv, timeout=60):
                if argv[0] == 'click':
                    clicks.append(argv)
                return {'state': {'mode': 'ready', 'editing': False}, 'context_id': 'c'}

            def evaluate(_session, _ctx, expression, timeout='60s'):
                if 'ids:lis()' in expression:
                    return {'ids': [], 'before': 'old'}
                if 'const base=new Set' in expression:
                    return {'state': 'pending', 'message_id': '9', 'thinking': True}
                if 'jump to present' in expression:
                    return ''  # the channel already shows its latest messages
                if 'const t="' in expression:
                    return expression.split('const t="', 1)[1].split('"', 1)[0]
                return []

            code, out = self.run_main(args('click', message='9', button='Next'), Path(home), _bsk_once=bsk, evaluate=evaluate,
                                      bot_identity=lambda _home: {'id': '88', 'name': 'Elo Beta'}, require_beta_message=lambda *_a: None)
            self.assertEqual(code, 3)
            self.assertEqual(out['state'], 'uncertain')
            self.assertEqual(len(clicks), 1)


    def test_a_refusal_is_exit_2_only_while_nothing_was_clicked(self):
        """2026-12-08 reviews: a 429 on the identity lookup after the click, or a screenshot that could not find the answer,
        returned exit 2, which invites a resend."""
        qa = runpy.run_path(str(SCRIPT))

        def refuse(*_a):
            raise qa['Refused']('Discord API 429')
        beta = lambda _home: {'id': '88', 'name': 'Elo Beta'}  # noqa: E731
        for where, identity, waited, shot, expected in (('identity lookup', refuse, None, False, (2, 0)),
                                                        ('answer wait', beta, refuse, False, (3, 1)),
                                                        ('evidence screenshot', beta, None, True, (0, 1))):
            with self.subTest(failing=where), tempfile.TemporaryDirectory() as home:
                state = Path(home) / '.dori/elobot/state'
                state.mkdir(parents=True)
                (state / 'beta-qa-sessions.json').write_text(json.dumps({'qa-a': {'session': 's1', 'channel': '100'}}))
                clicks = []

                def bsk(*argv, timeout=60):
                    if argv[0] == 'click':
                        clicks.append(argv)
                    return {'state': {'mode': 'ready', 'editing': False}, 'context_id': 'c'}

                def evaluate(_session, _ctx, expression, timeout='60s'):
                    if 'ids:lis()' in expression:
                        return {'ids': [], 'before': 'old'}
                    if 'const base=new Set' in expression:
                        return waited() if waited else {'state': 'done', 'message_id': '9'}
                    if shot and 'return mark(li(' in expression:
                        return None  # the answer scrolled away before its screenshot
                    if 'jump to present' in expression:
                        return ''  # the channel already shows its latest messages
                    if 'const t="' in expression:
                        return expression.split('const t="', 1)[1].split('"', 1)[0]
                    return []

                qa['main'].__globals__.update(_bsk_once=bsk, evaluate=evaluate, bot_identity=identity,
                                              require_beta_message=lambda *_a: None)
                out = io.StringIO()
                with redirect_stdout(out), mock.patch.dict('os.environ', {'HELIO_TEST_CHANNEL': '100'}):
                    code = qa['main'](args('click', message='9', button='Next',
                                           **({'screenshot': str(Path(home) / 'a.png')} if shot else {})), home=Path(home))
                self.assertEqual((code, len(clicks)), expected)
                if shot:
                    self.assertIn('screenshot_error', json.loads(out.getvalue().splitlines()[-1]))


class LivePageChangeTests(unittest.TestCase):
    def test_covered_target_and_lost_acknowledgement_are_not_retried(self):
        for response, expected in [
            ({'code': 'target_covered', 'data': {'effect_state': 'none'}}, 'Refused'),
            ({'code': 'permission_denied', 'message': 'target is covered', 'data': {'effect_state': 'none'}}, 'Refused'),
            ({'code': 'transport_error'}, 'Uncertain'),
        ]:
            with self.subTest(response=response):
                qa = runpy.run_path(str(SCRIPT))
                run = mock.Mock(return_value=mock.Mock(returncode=1, stdout=json.dumps(response), stderr=''))
                qa['act'].__globals__.update(subprocess=mock.Mock(run=run), evaluate=lambda *_a: {'inside': 'Nitro'})
                with self.assertRaises(qa[expected]):
                    qa['act']('click', 's', 'c', 'token')
                run.assert_called_once()

    def test_an_executed_failure_or_script_error_is_never_repeated(self):
        qa = runpy.run_path(str(SCRIPT))
        calls = []

        def executed(*argv, timeout=60):
            calls.append(argv[0])
            if argv[:2] == ('cooperate', 'sync'):
                return {'state': {'mode': 'ready', 'editing': False}, 'context_id': 'c', 'observation_id': f'o{len(calls)}'}
            if argv[0] == 'evaluate':
                return {'ok': False, 'error': 'TypeError: x is null'}
            raise qa['Refused']('click failed after dispatch')

        qa['bsk'].__globals__['_bsk_once'] = executed
        with self.assertRaises(qa['Refused']):
            qa['bsk']('click', '--session', 's', '--context', 'c0', '--selector', 'x')
        with self.assertRaisesRegex(qa['Refused'], 'page script failed'):
            qa['evaluate']('s', 'c0', '1')
        self.assertEqual(calls, ['click', 'cooperate', 'evaluate'])

    def test_a_failed_start_stops_the_session_it_created(self):
        with tempfile.TemporaryDirectory() as home:
            elobot = Path(home) / '.dori/elobot'
            elobot.mkdir(parents=True)
            (elobot / 'qa-accounts.json').write_text(json.dumps({'qa-a': {'account': 'Dominik', 'browser': 'b1'}}))
            stopped = []

            def bsk(*argv, timeout=60):
                if argv[:2] == ('session', 'list'):
                    return []
                if argv[:2] == ('session', 'start'):
                    return {'session_id': 'new'}
                if argv[:2] == ('session', 'stop'):
                    stopped.append(argv[2])
                    return {}
                raise qa_refused('navigation failed')

            qa = runpy.run_path(str(SCRIPT))
            qa_refused = qa['Refused']
            main = qa['main']
            main.__globals__.update(_bsk_once=bsk, subprocess=mock.Mock(run=mock.Mock(
                return_value=mock.Mock(returncode=0, stdout='ready', stderr=''))))
            with redirect_stdout(io.StringIO()), mock.patch.dict('os.environ', {'HELIO_TEST_CHANNEL': '100', 'HELIO_TEST_CATEGORY': 'cat', 'HELIO_ADMIN_GUILD': '1'}):
                code = main(args('start'), home=Path(home))
            self.assertEqual((code, stopped), (2, ['new']))


class StrictBrowser:
    """BrowserSkill's cooperation rules: scripts and navigation need an unused observation from the latest sync,
    input invalidates observations, and the first script after navigating meets Discord's still-loading media."""

    def __init__(self, qa, account_path, detected=True, clicks_to_fill=1, cover=None, answer=None, dialog=('Page number',), page=None,
                 send_failure=None, older=False):
        self.older, self.jump, self.jumps = older, None, 0  # Discord opened the channel at its first unread message
        self.page = {} if page is None else page  # the open dialog's mark, kept across calls like the real tab
        self.qa, self.path, self.issued, self.calls, self.syncs, self.media_loading = qa, account_path, set(), [], 0, False
        self.answer, self.dialog = answer or {'state': 'done', 'message_id': '9', 'author': 'Elo Beta', 'embeds': []}, list(dialog)
        self.filled = self.sent = False
        self.send_failure = send_failure
        self.scripts, self.detected, self.clicks, self.clicks_to_fill, self.cover = [], detected, 0, clicks_to_fill, cover

    def __call__(self, *argv, timeout=60):
        self.calls.append(argv[0])
        if argv[:2] == ('cooperate', 'sync'):
            self.syncs += 1
            self.issued = {f'o{self.syncs}'}
            return {'state': {'mode': 'ready', 'editing': False}, 'context_id': f'c{self.syncs}', 'observation_id': f'o{self.syncs}'}
        if argv[0] in ('evaluate', 'navigate') and '--context' in argv:
            observation = argv[argv.index('--observation') + 1] if '--observation' in argv else None
            if observation not in self.issued:
                raise self.qa['Refused']('This action requires an unused strict observation', unexecuted=True)
            self.issued.discard(observation)
            if argv[0] == 'evaluate' and self.media_loading:
                self.media_loading = False
                raise self.qa['Refused']('The media source changed; synchronize and replan', unexecuted=True)
        if argv[0] == 'wait-for-element' and self.send_failure == 'mention timeout':
            raise self.qa['Refused']('timed out waiting for mention')
        if argv[0] == 'screenshot' and '--context' in argv:
            raise self.qa['Refused']('invalid_params action conditions (--context, --depends-on, --observation, --expect) '
                                     'apply only to guarded browser actions and read (--context)', unexecuted=True)
        if argv[0] == 'click' and self.jump and f'"{self.jump}"' in argv[argv.index('--selector') + 1]:
            self.older, self.jump, self.jumps = False, None, self.jumps + 1
            self.issued.clear()
            return {}
        if argv[0] == 'click' and self.cover:
            raise self.qa['Refused']('The pointer target is covered or unavailable; synchronize before clicking',
                                     unexecuted=self.send_failure != 'unknown effect')
        if argv[0] in ('click', 'press', 'fill', 'navigate'):
            self.issued.clear()
            self.clicks += argv[0] == 'click'
            self.filled = self.clicks >= self.clicks_to_fill
            self.sent = self.sent or (argv[0] == 'press' and argv[1] == 'Enter')
            self.media_loading = argv[0] == 'navigate'
            if self.sent and self.send_failure == 'press transport':
                raise self.qa['Refused']('Enter acknowledgement lost')
        if argv[:2] == ('session', 'list'):
            return []
        if argv[:2] == ('session', 'start'):
            return {'session_id': 's1'}
        if argv[0] != 'evaluate':
            return {}
        script = argv[-1]
        self.scripts.append(script)
        if self.sent and self.send_failure == 'composer check' and 'if(!editorText())return' in script:
            raise self.qa['Refused']('Composer observation refused')
        if 'const truth=' in script:
            truth = json.loads(script.split('const truth=', 1)[1].split(',bot=', 1)[0])
            rows = [{'id': i, 'expected': v, 'detected': v if self.detected else False, 'author': '', 'author_id': ''} for i, v in truth.items()]
            return {'ok': True, 'result': json.dumps({'composer': True, 'messages': 5, 'account': True, 'identity': rows})}
        if 'location.pathname' in script:
            return {'ok': True, 'result': json.dumps({'path': self.path, 'account': 'Dominik dominikisop'})}
        if 'jump to present' in script:
            if 'const end=' in script:
                return {'ok': True, 'result': 'older' if self.older else 'present'}
            self.jump = script.split('const t="', 1)[1].split('"', 1)[0] if self.older else None
            return {'ok': True, 'result': self.jump or ''}
        if 'const t="' in script:
            return {'ok': True, 'result': script.split('const t="', 1)[1].split('"', 1)[0]}
        if 'const base=new Set' in script:
            if self.answer['state'] != 'modal':
                return {'ok': True, 'result': json.dumps(self.answer)}
            self.page['tag'] = json.loads(script.split(',tag=', 1)[1].split(';', 1)[0])
            return {'ok': True, 'result': json.dumps({**self.answer, 'tag': self.page['tag']})}
        if 'ids:lis()' in script:
            ready = self.filled and not self.sent and 'editor:editorText()' in script
            return {'ok': True, 'result': json.dumps({'ids': [], 'before': 'old',
                                                      'editor': '/leaderboard lb_type: Hitrate' if ready else ''})}
        if 'elementFromPoint' in script:
            return {'ok': True, 'result': json.dumps({'covered_by': self.cover, 'inside': ''})}
        if 'map(fieldName)' in script:
            marked = self.page.get('tag') and f'data-helio-qa-modal=\\"{self.page["tag"]}\\"' in script
            return {'ok': True, 'result': json.dumps({'fields': self.dialog} if marked else {})}
        if 'DataTransfer' in script:
            return {'ok': True, 'result': 'PASTED'}
        if 'if(o)return o.innerText.trim()' in script:
            return {'ok': True, 'result': 'Hitrate'}
        if 'x.includes(' in script:
            return {'ok': True, 'result': '/leaderboard lb_type:' if self.filled else ''}
        if 'if(!editorText())return' in script or 'return editorText();' in script:
            if 'draft' in self.page:
                return {'ok': True, 'result': self.page['draft']}
            # An empty message box reads as '': before the mention is clicked and once the command is sent.
            return {'ok': True, 'result': '/leaderboard lb_type: Hitrate' if self.filled and not self.sent else ''}
        return {'ok': True, 'result': '[]'}


class BrowserSkillContractTests(unittest.TestCase):
    def drive(self, home, namespace, **patches):
        qa = runpy.run_path(str(SCRIPT))
        browser = StrictBrowser(qa, '/channels/1033924790513311756/100', patches.pop('detected', True), patches.pop('clicks_to_fill', 1),
                                patches.pop('cover', None), patches.pop('answer', None), patches.pop('dialog', ('Page number',)),
                                patches.pop('page', None), patches.pop('send_failure', None), patches.pop('older', False))
        qa['main'].__globals__.update(_bsk_once=browser, bot_identity=lambda _home: {'id': '88', 'name': 'Elo Beta'}, subprocess=mock.Mock(
            run=mock.Mock(return_value=mock.Mock(returncode=0, stdout='ready', stderr=''))), **patches)
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict('os.environ', {'HELIO_TEST_CHANNEL': '100', 'HELIO_TEST_CATEGORY': 'cat', 'HELIO_ADMIN_GUILD': '1'}):
            code = qa['main'](namespace, home=home)
        return code, json.loads(out.getvalue().strip().splitlines()[-1]), browser

    def test_existing_draft_is_preserved_before_posting_a_mention(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            qa = runpy.run_path(str(SCRIPT))
            qa['save_sessions'](home, {'qa-a': {'session': 's1', 'channel': '100'}})
            discord = {'collect': lambda *_a: ({'help': '</help:1>'}, {'help': []}), 'mention': mock.Mock()}
            code, out, browser = self.drive(home, args('run', 'help'), page={'draft': 'unrelated message'},
                                            rest=lambda _home: (discord, 't'))
            self.assertEqual((code, browser.clicks, browser.sent), (2, 0, False), out)
            discord['mention'].assert_not_called()
            self.assertIn('preserve', out['error'])
            self.assertNotIn('unrelated message', out['error'])

    def test_mention_timeout_cleans_up_without_sending_the_command(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            qa = runpy.run_path(str(SCRIPT))
            qa['save_sessions'](home, {'qa-a': {'session': 's1', 'channel': '100'}})
            posted = []
            def mention(*_args):
                posted.append('555')
                print('{"message_id":"555"}')

            discord = {'collect': lambda *_a: ({'help': '</help:1>'}, {'help': []}),
                       'placement': lambda *_a: {}, 'source_root': lambda: None,
                       'mention': mention, 'delete_mentions': lambda *_a: posted.clear()}
            code, out, browser = self.drive(home, args('run', 'help'), send_failure='mention timeout',
                                            rest=lambda _home: (discord, 't'))
            self.assertEqual((code, posted, browser.sent), (2, [], False), out)
            self.assertIn('timed out', out['error'])

    def test_start_doctor_run_and_click_follow_browser_and_discord_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / '.dori/elobot').mkdir(parents=True)
            (home / '.dori/elobot/qa-accounts.json').write_text(json.dumps({'qa-a': {'account': 'Dominik', 'browser': 'b1'}}))
            commands = runpy.run_path(str(SCRIPT.with_name('helio_beta_commands.py')))

            def mention(_token, home_, _table, _test, _path, channel):
                (home_ / '.dori/elobot/state/beta-command-mentions.json').write_text(json.dumps([{'channel': channel, 'message': '555'}]))
                print(json.dumps({'message_id': '555', 'warning': '/leaderboard may only work in the channel it belongs to'}))

            def call(_token, _method, path):
                if path.startswith('/channels/') and '/messages/' in path:
                    message = path.rsplit('/', 1)[1]
                    if message not in ('9', '8'):  # an ephemeral reply: Discord's API cannot fetch it
                        raise RuntimeError('Discord HTTP 404')
                    return {'id': message, 'author': {'id': {'9': '88', '8': '66'}[message]}}
                if 'messages' in path:
                    return [{'id': '9', 'author': {'id': '88'}}, {'id': '8', 'author': {'id': '66'}}]
                return {'id': '88', 'username': '.Elo Beta'}

            discord = {'call': call, 'collect': lambda *_a: ({'leaderboard': '</leaderboard:1>'}, {'leaderboard': LEADERBOARD}), 'placement': lambda *_a: {}, 'source_root': lambda: None,
                       'mention': mention, 'CommandsError': RuntimeError, 'delete_mentions': lambda *_a: 1,
                       'paste_expression': commands['paste_expression']}
            api = {'rest': lambda _home: (discord, 't')}
            scripts = []

            def drive(namespace, **patches):
                code, out, browser = self.drive(home, namespace, **patches)
                scripts.extend(browser.scripts)
                return code, out, browser

            code, out, _ = drive(args('start'))
            self.assertEqual((code, out['state']), (0, 'ready'), out)
            # 2026-12-08 live QA: Discord opened the channel at the account's first unread message, so the doctor matched
            # no recent message and run never saw its command mention. Each jumps to the latest messages first.
            for action, extra in (('start', {}), ('doctor', api)):
                with self.subTest(older_messages=action):
                    code, out, browser = drive(args(action), older=True, **extra)
                    self.assertEqual((code, out['state'], browser.jumps), (0, 'ready' if action == 'start' else 'ok', 1), out)
            code, out, _ = drive(args('doctor'), **api)
            self.assertEqual((code, out['state'], out['authorship_checked']), (0, 'ok', 2), out)
            # Elo Beta's message not recognised on the page is caught before any command is sent.
            code, out, _ = drive(args('doctor'), detected=False, **api)
            self.assertEqual((code, out['state'], [row['id'] for row in out['wrong']]), (2, 'drift', ['9']), out)
            # Discord ignored the first mention click; the second fills the box and the command is sent once.
            shot = str(home / 'answer.png')
            code, out, browser = drive(args('run', 'leaderboard', opt=['lb_type=Hitrate'], screenshot=shot), clicks_to_fill=2,
                                       older=True, **api)
            self.assertEqual((code, out['state'], out['message_id'], browser.jumps), (0, 'done', '9', 1), out)
            # 2026-12-08 live QA: BrowserSkill 0.6 refuses a context on screenshots, so evidence was never captured.
            self.assertEqual((out.get('screenshot'), out.get('screenshot_error')), (shot, None), out)
            self.assertIn('may only work in the channel', out['warning'])
            self.assertEqual((browser.calls.count('click'), browser.calls.count('press')), (3, 2))  # the jump, then two mention clicks
            for failure, expected in (('composer check', (0, 'done')), ('press transport', (3, 'uncertain'))):
                with self.subTest(failure=failure):
                    code, out, browser = drive(args('run', 'leaderboard', opt=['lb_type=Hitrate']),
                                               send_failure=failure, **api)
                    self.assertTrue(browser.sent)
                    self.assertEqual(browser.calls.count('press'), 2)  # one Tab, one Enter
                    self.assertEqual((code, out['state']), expected, out)
            code, out, browser = drive(args('run', 'leaderboard', opt=['lb_type=Hitrate']), clicks_to_fill=9, **api)
            self.assertEqual((code, browser.calls.count('click'), browser.calls.count('press')), (2, 3, 0), out)
            self.assertIn('after 3 clicks', out['error'])
            code, out, browser = drive(args('click', message='9', button='Next'), **api)
            self.assertEqual((code, out['state'], out['message_id']), (0, 'done', '9'), out)
            self.assertEqual(browser.calls.count('click'), 1)
            # 2026-12-08 review: a control on another bot's message (8, posted by 66) would act on that bot.
            for action, options in (('click', {'button': 'Next'}), ('select', {'menu': 'Season', 'option': '13'})):
                code, out, browser = drive(args(action, message='8', **options), **api)
                self.assertEqual((code, browser.calls), (2, []), out)
                self.assertIn('not Elo Beta', out['error'])
            # 2026-12-08 review: an ephemeral reply cannot be fetched, so the controls of one Elo Beta sent in answer to
            # a QA action may be used; another unfetchable message may not.
            ephemeral = {'state': 'done', 'message_id': '77', 'author': 'Elo Beta', 'embeds': [], 'ephemeral': True, 'fresh': True}
            code, out, _ = drive(args('click', message='9', button='Preview'), answer=ephemeral, **api)
            self.assertEqual(out['message_id'], '77', out)
            code, out, browser = drive(args('click', message='77', button='Confirm'), **api)
            self.assertEqual((code, browser.calls.count('click')), (0, 1), out)
            # A public answer is not remembered: Discord can confirm its author, so it must (here it cannot).
            public = {'state': 'done', 'message_id': '78', 'author': 'Elo Beta', 'embeds': [], 'fresh': True}
            drive(args('click', message='9', button='Next'), answer=public, **api)
            # Nor is an edited target that reads as ephemeral (2026-12-08 review: its text could claim it).
            edited = {'state': 'done', 'message_id': '79', 'author': 'Other', 'embeds': [], 'ephemeral': True, 'fresh': False}
            drive(args('click', message='9', button='Next'), answer=edited, **api)
            for unconfirmed in ('76', '78', '79'):
                code, out, browser = drive(args('click', message=unconfirmed, button='Confirm'), **api)
                self.assertEqual((code, browser.calls), (2, []), out)
                self.assertIn('could not confirm', out['error'])
            # 2026-12-08 review: a form is filled only while the very dialog Elo Beta's control opened is open. Any
            # other, even one with the same fields, could be another bot's. The click above answered with a message.
            tab = {}
            code, out, browser = drive(args('form', field=['Page=5']), page=tab, **api)
            self.assertEqual((code, browser.calls.count('fill')), (2, 0), out)
            self.assertIn('no form opened', out['error'])
            modal = {'state': 'modal', 'title': 'Jump', 'fields': ['Page number']}
            code, out, _ = drive(args('click', message='9', button='Jump'), answer=modal, page=tab, **api)
            self.assertEqual(out['state'], 'modal', out)
            # An unrelated dialog can arrive immediately after a legitimate click. Timing alone
            # doesn't identify a field. Refuse ambiguous matches without filling or submitting.
            for names in [('',), ('Page number', 'Page size')]:
                code, out, browser = drive(args('form', field=['Page=5']), dialog=names, page=tab, **api)
                self.assertEqual((code, browser.calls.count('fill'), browser.calls.count('click')), (2, 0, 0), out)
            tab['tag'] = None  # it closed, and another dialog with the same field opened in its place
            code, out, browser = drive(args('form', field=['Page=5']), page=tab, **api)
            self.assertEqual((code, browser.calls.count('fill')), (2, 0), out)
            self.assertIn('no longer open', out['error'])
            drive(args('click', message='9', button='Jump'), answer=modal, page=tab, **api)
            code, out, browser = drive(args('click', message='9', button='Spectate'), cover="DIV What's new", **api)
            self.assertEqual(browser.calls.count('click'), 1)
            self.assertIn('Recover the test view', out['error'])
            self.assertEqual(code, 2, out)
            self.assertIn("What's new", out['error'])
            code, out, browser = drive(args('form', field=['Page=5']), page=tab, **api)
            self.assertEqual((code, out['state'], browser.calls.count('fill')), (0, 'done', 1), out)
            # The form edits the message whose button opened it, and that message's text was taken before submitting.
            self.assertIn('target="9"', [x for x in browser.scripts if 'const base=new Set' in x][-1])
            self.assertIn('const target="9"', [x for x in browser.scripts if 'ids:lis()' in x][-1])
            drive(args('click', message='9', button='Jump'), answer=modal, page=tab, **api)
            code, out, browser = drive(args('form', field=['Season=13']), page=tab, **api)
            self.assertEqual((code, browser.calls.count('fill')), (2, 0), out)
            self.assertIn('Page number', out['error'])
            code, out, browser = drive(args('click', message='9', button='Spectate'), cover='Nitro',
                                       send_failure='unknown effect', **api)
            self.assertEqual((code, out['state'], browser.calls.count('click')), (3, 'uncertain', 1), out)
            parsed = subprocess.run(['bun', '-e', 'const t=new Bun.Transpiler({loader:"js"});for(const s of JSON.parse(await Bun.stdin.text()))t.transformSync(s)'],
                                    input=json.dumps(scripts), capture_output=True, text=True, timeout=60)
            self.assertEqual(parsed.returncode, 0, parsed.stderr)
            self.assertTrue(scripts)

    def test_manual_mention_fallback_stays_in_browserskill_for_untracked_controls(self):
        runbook = SCRIPT.parents[1] / 'agent/runbooks/discord-qa-workflow.md'
        fallback = next(line for line in runbook.read_text().splitlines() if 'QA_MENTION_FAILED' in line)
        self.assertIn('bsk evaluate', fallback)
        self.assertNotRegex(fallback, r'`(?:helio beta qa )?(?:click|select|form)`')


FAKE_PAGE = r"""
const state = JSON.parse(process.env.PAGE_STATE);
const item = id => ({ id: 'chat-messages-1-' + id, previousElementSibling: null, get innerText() { return state.texts[id]; },
  querySelector: sel => sel.startsWith('[id^="message-username-"]') ? { innerText: state.authors[id], closest: () => null } : null,
  querySelectorAll: () => [] });
globalThis.document = {
  querySelectorAll: sel => sel.startsWith('li[id^="chat-messages-"]') ? Object.keys(state.texts).map(item) : [],
  querySelector: sel => sel === '[role=dialog]' && state.dialog ? { innerText: 'Jump to page', querySelector: () => ({}), querySelectorAll: () => [] } : null,
  getElementById: () => null };
setTimeout(() => Object.assign(state, state.later), state.after);
console.log(await eval(await Bun.stdin.text()));
"""


class WaitScriptBehaviourTests(unittest.TestCase):
    """Runs the generated wait script in Bun against a small fake Discord page."""

    def wait(self, state, **options):
        qa = runpy.run_path(str(SCRIPT))
        script = qa['wait_script'](['chat-messages-1-9'], '9', {'id': '88', 'name': '.Elo Beta'}, 3000, **options)
        result = subprocess.run(['bun', '-e', FAKE_PAGE], input=script, capture_output=True, text=True, timeout=30,
                                env={**os.environ, 'PAGE_STATE': json.dumps(state)})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_submitted_form_closing_is_not_a_new_form_and_the_edited_message_is_the_answer(self):
        state = {'texts': {'9': 'page 1/18'}, 'authors': {'9': '.Elo Beta\nAPP'}, 'dialog': True, 'after': 200,
                 'later': {'dialog': False, 'texts': {'9': 'page 5/18'}}}
        out = self.wait(state, before='page 1/18', dialog=True)
        self.assertEqual((out['state'], out['message_id']), ('done', '9'))

    def test_a_new_reply_outranks_a_change_to_the_message_whose_control_was_used(self):
        state = {'texts': {'9': 'leaderboard'}, 'authors': {'9': '.Elo Beta\nAPP'}, 'dialog': False, 'after': 200,
                 'later': {'texts': {'9': 'leaderboard (button busy)', '10': 'Only you can see this. Not your leaderboard'},
                           'authors': {'9': '.Elo Beta\nAPP', '10': '.Elo Beta\nAPP'}}}
        out = self.wait(state, before='leaderboard')
        self.assertEqual((out['state'], out['message_id'], out['also'], out['fresh']), ('done', '10', ['9'], True))

    def test_another_app_whose_name_starts_with_elo_betas_is_not_its_answer(self):
        """2026-12-08 review: a name prefix matched, and the message's controls were then trusted as Elo Beta's."""
        state = {'texts': {'9': 'leaderboard'}, 'authors': {'9': '.Elo Beta\nAPP'}, 'dialog': False, 'after': 200,
                 'later': {'texts': {'9': 'leaderboard', '10': 'Confirm?'}, 'authors': {'9': '.Elo Beta\nAPP', '10': '.Elo Beta Preview\nAPP'}}}
        self.assertEqual(self.wait(state, before='leaderboard')['state'], 'pending')

    def test_an_edit_made_before_the_wait_started_is_still_the_answer(self):
        state = {'texts': {'9': 'page 5/18'}, 'authors': {'9': '.Elo Beta\nAPP'}, 'dialog': False, 'after': 0, 'later': {}}
        out = self.wait(state, before='page 1/18')
        self.assertEqual((out['state'], out['fresh']), ('done', False))


class PageScriptTests(unittest.TestCase):
    def test_search_editor_does_not_hide_a_message_draft_or_receive_the_paste(self):
        qa = runpy.run_path(str(SCRIPT))
        commands = runpy.run_path(str(SCRIPT.with_name('helio_beta_commands.py')))
        source = """
const search = {innerText:'',dispatchEvent(){throw Error('pasted into search')}};
const composer = {innerText:'draft',dispatchEvent(e){e.defaultPrevented=true}};
globalThis.DataTransfer=class {setData(){}};
globalThis.ClipboardEvent=class {};
const matches = sel=>sel.includes('Message')?[composer]:[search,composer];
globalThis.document={querySelector:s=>matches(s)[0],querySelectorAll:matches};
const [read,paste]=JSON.parse(await Bun.stdin.text());
console.log(JSON.stringify([await eval(read),eval(paste)]));
"""
        scripts = [qa['page']('return editorText();'), commands['paste_expression']('option')]
        result = subprocess.run(['bun', '-e', source], input=json.dumps(scripts), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ['draft', 'PASTED'])

    def test_mention_targets_the_visible_command_span_only_in_its_own_message(self):
        qa = runpy.run_path(str(SCRIPT))
        script = qa['page']('const t="test";' + qa['mention_finder']('555', 'match base scout'))
        source = """
let marked=null;
const span=name=>({children:[],innerText:'match base scout',scrollIntoView(){},
  getBoundingClientRect:()=>({x:0,y:0,width:20,height:10}),setAttribute(){marked=name}});
const leaf=span('covered'),visible=span('visible'),other=span('unrelated');
const box={querySelectorAll:()=>[leaf],contains:e=>e===leaf||e===visible};
const script=await Bun.stdin.text();
for(const hit of [visible,other]){
  marked=null;
  globalThis.document={querySelector:()=>box,elementFromPoint:()=>hit};
  await eval(script);
  console.log(marked);
}
"""
        result = subprocess.run(['bun', '-e', source], input=script, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['visible', 'null'])

    def test_generated_page_scripts_parse(self):
        qa = runpy.run_path(str(SCRIPT))
        scripts = [qa['baseline_script'](), qa['wait_script'](['a'], '9', {'id': '88', 'name': 'Elo Beta'}, 1000)]
        for source in filter(None, scripts):
            result = subprocess.run(['bun', '-e', 'new Bun.Transpiler({loader:"js"}).transformSync(await Bun.stdin.text())'],
                                    input=source, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
