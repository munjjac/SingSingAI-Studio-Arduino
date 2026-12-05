import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from hardware_studio.boards import get_board, board_catalog, validate_assignments, UNO_BOARD
from hardware_studio.arduino_project import board_fqbn
from hardware_studio.request_contract import prepare_request, inspect_contract
from hardware_studio.model import build_messages
from hardware_studio.codecheck import inspect_code
from hardware_studio.build import BuildManager
from hardware_studio.board_packages import BoardPackages, PACKAGES

def row(pin, function): return {'id':str(pin),'pin':pin,'function':function}

class AVRBoardsTests(unittest.TestCase):
    def test_fqbn_variants_and_idf_catalog(self):
        self.assertEqual('arduino:avr:uno',board_fqbn({'board':UNO_BOARD}))
        self.assertIn('cpu=atmega328old',board_fqbn({'board':'arduino-nano-old'}))
        self.assertIn('cpu=8MHzatmega32U4',board_fqbn({'board':'sparkfun-promicro-3v3'}))
        with patch('hardware_studio.embedded_packages.EmbeddedPackages.boards', return_value=[]):
            self.assertEqual(10,len(board_catalog()))
        self.assertTrue(all(b['target']!='avr' for b in board_catalog('espidf')))
        with self.assertRaises(ValueError): get_board('not-a-board')

    def test_uno_pwm_is_fixed_to_physical_pwm_pins(self):
        self.assertTrue(validate_assignments([row(9,'pwm')],UNO_BOARD)['valid'])
        self.assertFalse(validate_assignments([row(8,'pwm')],UNO_BOARD)['valid'])
        self.assertFalse(validate_assignments([{**row(9,'pwm'),'frequency':5000}],UNO_BOARD)['valid'])
        self.assertFalse(validate_assignments([{**row(9,'pwm'),'resolution':10}],UNO_BOARD)['valid'])
        report=validate_assignments([row(5,'pwm'),row(6,'pwm'),row(9,'pwm')],UNO_BOARD)
        self.assertEqual(2,report['resources']['pwm_timers_used'])
        self.assertEqual(6,report['resources']['pwm_channels_total'])

    def test_analog_only_nano_and_fixed_i2c_pins(self):
        self.assertTrue(validate_assignments([row(20,'adc')],'arduino-nano')['valid'])
        self.assertFalse(validate_assignments([row(20,'digital_out')],'arduino-nano')['valid'])
        self.assertFalse(validate_assignments([row(20,'adc')],UNO_BOARD)['valid'])
        self.assertFalse(validate_assignments([row(4,'i2c_sda'),row(5,'i2c_scl')],UNO_BOARD)['valid'])
        self.assertTrue(validate_assignments([row(18,'i2c_sda'),row(19,'i2c_scl')],UNO_BOARD)['valid'])

    def test_promicro_excludes_unexposed_pins_and_supports_analog_aliases(self):
        board=get_board('sparkfun-promicro-5v')
        self.assertNotIn(13,[p['number'] for p in board['pins']])
        self.assertNotIn(22,[p['number'] for p in board['pins']])
        self.assertEqual(4,board['pin_aliases']['A6'])
        self.assertEqual(18,board['pin_aliases']['A0'])

    def test_natural_pin_aliases_are_board_aware_and_executed(self):
        rows,contract=prepare_request('A0에 가변저항을 연결했어',[],framework='arduino',board_id=UNO_BOARD)
        self.assertEqual(14,rows[0]['pin'])
        self.assertTrue(inspect_contract('void loop(){analogRead(A0);}',contract)['valid'])
        self.assertFalse(inspect_contract('void loop(){analogRead(A1);}',contract)['valid'])
        rows,_=prepare_request('D9 LED를 켜줘',[],framework='arduino',board_id=UNO_BOARD)
        self.assertEqual(9,rows[0]['pin'])
        with self.assertRaises(ValueError): prepare_request('A8 가변저항',[],framework='arduino',board_id=UNO_BOARD)

    def test_shared_32u4_analog_alias_does_not_become_wrong_channel(self):
        rows,contract=prepare_request('A6 가변저항 읽기',[],framework='arduino',board_id='arduino-micro')
        self.assertEqual(4,rows[0]['pin'])
        self.assertTrue(inspect_contract('void loop(){analogRead(A6);}',contract)['valid'])

    def test_avr_prompt_and_checker_use_avr_apis(self):
        messages=build_messages('가변저항으로 PWM 제어','', '', '',assignments=[row(9,'pwm')],board_id=UNO_BOARD)
        text='\n'.join(m['content'] for m in messages)
        self.assertIn('analogWrite',text); self.assertIn('0..1023',text); self.assertIn('SRAM 2048',text)
        self.assertNotIn('bool ledcAttach',text)
        self.assertFalse(inspect_code('void setup(){ledcAttach(9,5000,8);} void loop(){}',[row(9,'pwm')],board_id=UNO_BOARD)['valid'])
        self.assertTrue(inspect_code('const int sensor=A0; void setup(){} void loop(){analogRead(sensor);}',[row(14,'adc')],board_id=UNO_BOARD)['valid'])

class BoardPackageTests(unittest.TestCase):
    def manager(self):
        folder=tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        return BoardPackages(BuildManager(Path(folder.name)))

    def wait(self,manager):
        deadline=time.monotonic()+5
        while manager.progress()['active'] and time.monotonic()<deadline: time.sleep(.01)
        self.assertFalse(manager.progress()['active'])

    def test_unknown_package_and_busy_build_never_start_cli(self):
        manager=self.manager(); build=threading.Lock(); model=threading.Lock()
        with patch.object(manager.builder,'_run') as run:
            with self.assertRaises(ValueError): manager.install('https://evil.test/index',build_lock=build,model_lock=model)
            build.acquire()
            with self.assertRaises(RuntimeError): manager.install('arduino:avr',build_lock=build,model_lock=model)
            self.assertFalse(model.locked());build.release();run.assert_not_called()

    def test_failed_install_releases_locks_and_can_retry(self):
        manager=self.manager();build=threading.Lock();model=threading.Lock()
        with patch.object(manager.store,'install',side_effect=RuntimeError('offline')):
            manager.install('arduino:avr',build_lock=build,model_lock=model);self.wait(manager)
        self.assertFalse(manager.progress()['success']);self.assertIn('offline',manager.progress()['log'])
        self.assertFalse(build.locked());self.assertFalse(model.locked())

    def test_sparkfun_installs_dependency_before_core_and_verifies(self):
        manager=self.manager(); calls=[]
        def install(package, version, progress):
            calls.append((package, version))
        installed={p['id']:{'version':p['version']} for p in PACKAGES}
        with patch.object(manager.store,'install',side_effect=install), patch.object(manager.store,'installed',return_value=installed):
            manager.install('SparkFun:avr',build_lock=threading.Lock(),model_lock=threading.Lock());self.wait(manager)
        self.assertTrue(manager.progress()['success'])
        self.assertEqual([('arduino:avr','1.8.8'),('SparkFun:avr','1.1.13')],calls)

class ArduinoPatchTests(unittest.TestCase):
    def test_repeated_literal_globals_are_redundant_but_new_or_changed_code_is_not(self):
        from hardware_studio.code_index import CodeIndex
        from hardware_studio.editing import remove_repeated_arduino_declarations
        source='const int pin=9;\nint brightness=0;\nint side=readValue();\nvoid loop(){}'
        blocks=CodeIndex().build({'main/sketch.ino':source})['blocks']
        aliases={f'B{i}':b for i,b in enumerate(blocks)}
        plan={'aliases':aliases,'chosen':list(aliases),'addition_paths':['main/sketch.ino']}
        added='// repeated pin\nconst int pin = 9;\nint brightness=0;\nint next=1;\nint side=readValue();\nint brightness=5;'
        patch={'additions':[{'path':'main/sketch.ino','after_block_id':'FILE_START','code':added}]}
        remove_repeated_arduino_declarations(patch,plan)
        result=patch['additions'][0]['code']
        self.assertNotIn('pin = 9',result);self.assertNotIn('brightness=0',result)
        self.assertIn('int next=1;',result);self.assertIn('int side=readValue();',result);self.assertIn('int brightness=5;',result)

    def test_redundant_normalization_cannot_change_other_paths_or_invalid_anchors(self):
        from hardware_studio.code_index import CodeIndex
        from hardware_studio.editing import remove_repeated_arduino_declarations
        block=CodeIndex().build({'main/sketch.ino':'const int pin=9;'})['blocks'][0]
        plan={'aliases':{'B1':block},'chosen':['B1'],'addition_paths':['main/sketch.ino']}
        for path,anchor in [('main/other.ino','FILE_START'),('main/sketch.ino','B999')]:
            patch={'additions':[{'path':path,'after_block_id':anchor,'code':'const int pin=9;'}]}
            remove_repeated_arduino_declarations(patch,plan)
            self.assertEqual('const int pin=9;',patch['additions'][0]['code'])

if __name__=='__main__':unittest.main()
