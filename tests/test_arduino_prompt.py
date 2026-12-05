"""Prompt routing regressions discovered with the real local Uno matrix."""
import unittest
from hardware_studio.arduino_prompt import behavior_guidance, wiring_context, remap_guidance, pin_reminder, debounce_requested


class ArduinoPromptTests(unittest.TestCase):
    def test_extracting_helpers_anchors_definitions_after_loop_and_passes_its_clock(self):
        from hardware_studio.editing import arduino_extraction_prompt
        plan = {'chosen': ['B7'], 'aliases': {'B7': {'kind': 'function', 'name': 'loop', 'path': 'main/sketch.ino',
                'text': 'void loop(){ unsigned long tick = millis(); }'}},
                'original_request': '두 기능을 함수로 만들어서 보기 쉽게 해줘'}
        text = arduino_extraction_prompt(plan)
        self.assertIn('"after_block_id": "B7"', text)
        self.assertIn('unsigned long tick', text)
        self.assertNotIn('"replacement"', arduino_extraction_prompt(plan, snippets=True))
        plan['original_request'] = 'LED 간격만 바꿔줘'
        self.assertEqual('', arduino_extraction_prompt(plan))

    def test_loop_mapping_does_not_request_a_timer_ramp_or_hysteresis(self):
        text=behavior_guidance('매 loop마다 ADC를 읽고 밝기 방향만 반대로. Apply a linear map for values in between.')
        self.assertIn('EVERY loop call',text)
        for unrelated in ('last-action timestamp','bidirectional ramp','Hysteresis'):
            self.assertNotIn(unrelated,text)

    def test_boundaries_survive_ambiguous_translation(self):
        text=behavior_guidance('600 이상, 400 이하, 800 초과, 200 미만. Above 600 and below 400.')
        for value in ('>= 600','<= 400','> 800','< 200'):self.assertIn(value,text)

    def test_once_at_boot_does_not_request_a_button_edge(self):
        self.assertNotIn('button press',behavior_guidance('setup에서 한 번만 EEPROM을 읽어. Read once at boot.'))

    def test_wiring_labels_are_not_cpp_variables_and_avr_adc_uses_alias(self):
        text=wiring_context([{'id':'pot','name':'pot','pin':14,'function':'adc'}],'arduino-uno-r3')
        self.assertIn('NOT a declared C++ identifier',text)
        self.assertIn('"pin_value": "A0"',text)
        self.assertIn('"device_label": "pot"',text)

    def test_pin_move_requires_all_runtime_branches(self):
        text=remap_guidance({'pins':[{'id':'led','previous_pin':9,'pin':11}]})
        self.assertIn('9 -> 11',text)
        self.assertIn('ALL command/conditional branches',text)

    def test_named_pins_follow_request_order_without_changing_bindings(self):
        rows=[{'name':'red','pin':8},{'name':'yellow','pin':9},{'name':'green','pin':10}]
        text=pin_reminder(rows,'red, green, yellow')
        self.assertLess(text.index('green uses pin 10'),text.index('yellow uses pin 9'))
        self.assertEqual('',pin_reminder(rows,'bright redder'))

    def test_stable_button_input_implies_debounce_but_held_level_does_not(self):
        self.assertTrue(debounce_requested('button을 누르면 45ms 동안 입력이 안정되면 인정해'))
        self.assertFalse(debounce_requested('button을 누르는 동안 LED를 켜 줘'))


if __name__=='__main__':unittest.main()
