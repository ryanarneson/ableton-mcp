import types
import pytest
from tests.test_remote_script_bridge import _load_script_module, make_instance
from tests.test_integrated_mixer import Param

@pytest.fixture
def setup():
    rs = _load_script_module(); inst = make_instance(rs)
    p = Param(.5, 0, 2); p.name = 'Frequency'; p.is_quantized = False
    p.str_for_value = lambda value: '%s kHz' % value
    dev = types.SimpleNamespace(name='Filter', class_name='AutoFilter', parameters=[p], can_have_chains=False)
    track = types.SimpleNamespace(name='T', devices=[dev])
    inst._song = types.SimpleNamespace(tracks=[track])
    args = {'target_id': inst._identity_for(track), 'device_id': inst._identity_for(dev), 'parameter_id': inst._identity_for(p), 'parameter_index': 0}
    return rs, inst, dev, p, args


def test_hz_khz_ms_seconds_conversion_without_writes(setup):
    rs, inst, dev, p, args = setup
    assert abs(inst._value_for_display(p, '1000 Hz') - 1) < 1e-6
    p.str_for_value = lambda value: '%s ms' % (value * 1000)
    assert abs(inst._value_for_display(p, '0.25 s') - .25) < 1e-6
    assert p.value == .5


@pytest.mark.parametrize('text', ['25R', '1 bananas', 'NaN Hz', '1 dB'])
def test_ambiguous_units_rejected_without_write(setup, text):
    rs, inst, dev, p, args = setup
    with pytest.raises(ValueError): inst._value_for_display(p, text)
    assert p.value == .5


def test_nonmonotonic_mapping_rejected(setup):
    rs, inst, dev, p, args = setup
    p.str_for_value = lambda value: '%s Hz' % (value if value < 1 else 2-value)
    with pytest.raises(ValueError, match='Nonmonotonic'): inst._value_for_display(p, '.5 Hz')


def test_discovery_has_no_writes_and_parameter_edit_requires_identity(setup):
    rs, inst, dev, p, args = setup
    result = inst._cmd_get_device_chain({})
    assert result['devices'][0]['parameters'][0]['parameter_id'] == args['parameter_id']
    assert p.value == .5
    bad = dict(args, device_id='stale', value=.2)
    with pytest.raises(rs.CommandFailure): inst._cmd_set_device_parameter_value(bad)
    op = inst._cmd_set_device_parameter_value(dict(args, display_value='1000 Hz'))
    assert abs(op.poll()['value'] - 1) < 1e-6; op.close()


def test_simpler_class_and_all_fields_preflight(setup):
    rs, inst, dev, p, args = setup
    with pytest.raises(ValueError, match='not Simpler'): inst._cmd_get_simpler({})
    dev.class_name = 'OriginalSimpler'; dev.voices=4; dev.retrigger=False; dev.playback_mode=0; dev.sample=None
    selector = {key: args[key] for key in ('target_id','device_id')}
    with pytest.raises(ValueError): inst._cmd_edit_simpler(dict(selector, voices=8, retrigger='false'))
    assert dev.voices == 4
    op = inst._cmd_edit_simpler(dict(selector, voices=8, retrigger=True))
    assert op.poll()['voices'] == 8; op.close()


def test_nested_rack_paths_and_bounds(setup):
    rs, inst, dev, p, args = setup
    child = types.SimpleNamespace(name='Child', class_name='Utility', parameters=[], can_have_chains=False)
    chain = types.SimpleNamespace(name='Chain', devices=[child])
    dev.can_have_chains=True; dev.chains=[chain]
    assert inst._resolve_device({'device_path':[0,0,0]})[1] is child
    with pytest.raises(ValueError): inst._resolve_device({'device_path':[0]*11})
    result=inst._cmd_get_rack({})
    assert result['chains'][0]['devices'][0]['device_path']==[0,0,0]


def test_a_db_value_is_found_on_a_parameter_that_bottoms_out_at_minus_infinity(setup):
    """Compressor Threshold and the faders read '-inf dB' at their lowest
    value, which is not a number the general display search can step over."""
    rs, inst, dev, p, args = setup
    p.min, p.max, p.value = 0.0, 1.0, 1.0
    p.str_for_value = lambda value: '-inf dB' if value == 0 else '%.2f dB' % (-70 + 76 * value)
    op = inst._cmd_set_device_parameter_value(dict(args, display_value='-20 dB'))
    try:
        op.poll()
    finally:
        op.close()
    assert p.value == pytest.approx(50 / 76.0, abs=1e-3)


@pytest.mark.parametrize('text, value', [('100 %', 1.0), ('55 %', 0.55), ('0 %', 0.0)])
def test_a_display_rounded_to_whole_numbers_can_be_hit(setup, text, value):
    """Reverb's Dry/Wet reads '55 %': many values share one reading, and the
    one in the middle of them is taken, not the edge where the reading flips."""
    rs, inst, dev, p, args = setup
    p.min, p.max = 0.0, 1.0
    p.str_for_value = lambda v: '%d %%' % round(v * 100)
    found = inst._value_for_display(p, text)
    assert p.str_for_value(found) == text and found == pytest.approx(value, abs=0.004)


def test_a_falling_rounded_display_can_be_hit(setup):
    rs, inst, dev, p, args = setup
    p.min, p.max = 0.0, 1.0
    p.str_for_value = lambda v: '%d %%' % round(100 - v * 100)
    assert inst._value_for_display(p, '25 %') == pytest.approx(0.75, abs=0.004)


def test_a_compressor_ratio_is_set_as_it_is_shown(setup):
    """Compressor's Ratio reads '4.00 : 1'."""
    rs, inst, dev, p, args = setup
    p.min, p.max = 0.0, 1.0
    p.str_for_value = lambda v: 'inf : 1' if v >= 1 else '%.2f : 1' % (1 + 9 * v)      # the top of the knob
    assert inst._value_for_display(p, '1.5 : 1') == pytest.approx(0.5 / 9, abs=1e-3)
    assert inst._value_for_display(p, '2:1') == pytest.approx(1 / 9.0, abs=1e-3)


@pytest.mark.parametrize('text, value', [('2', 0.0), ('4', 1.0), ('10', 2.0)])
def test_a_stepped_knob_that_live_does_not_flag_lands_on_a_whole_step(setup, text, value):
    """Glue Compressor's Ratio runs 0..2 and reads '2', '4', '10'; Live snaps
    anything between to a whole step, so only a whole step reads back."""
    rs, inst, dev, p, args = setup
    p.min, p.max = 0.0, 2.0
    p.str_for_value = lambda v: ['2', '4', '10'][int(round(v))]
    assert inst._value_for_display(p, text) == value
