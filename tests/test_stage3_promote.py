"""Tests for Stage 3 3D promotion."""

import numpy as np
import time

from stage3_geometry import promote, channels3d, tpms3d


def _reference_pin_fin_3d_scalar(params, resolution):
    """Scalar loop reference implementation matching the original nested-loop logic."""
    nx = ny = nz = resolution
    pin_diameter_px = int(params.get('pin_diameter_px', 8))
    nx_pins = int(params.get('nx_pins', 5))
    ny_pins = int(params.get('ny_pins', 5))

    volume = np.ones((nz, ny, nx), dtype=np.uint8)
    x_pitch = nx / (nx_pins + 1)
    y_pitch = ny / (ny_pins + 1)
    radius_sq = (pin_diameter_px / 2.0) ** 2

    for i in range(nx_pins):
        for j in range(ny_pins):
            pin_x = int((i + 1) * x_pitch)
            pin_y = int((j + 1) * y_pitch)
            for z in range(nz):
                for y in range(max(0, pin_y - pin_diameter_px),
                               min(ny, pin_y + pin_diameter_px)):
                    for x in range(max(0, pin_x - pin_diameter_px),
                                   min(nx, pin_x + pin_diameter_px)):
                        dx = x - pin_x
                        dy = y - pin_y
                        if dx * dx + dy * dy <= radius_sq:
                            volume[z, y, x] = 0
    return volume


def _reference_tpms_3d_meshgrid(params, height_mm, resolution, field_fn, geometry_type):
    """Meshgrid reference implementation matching the original 3D TPMS logic."""
    nx = ny = nz = resolution
    threshold = params.get('threshold', 0.0)
    wavelength_px = params.get('wavelength_px', 20.0)

    x = np.linspace(0, 2 * np.pi * nx / wavelength_px, nx)
    y = np.linspace(0, 2 * np.pi * ny / wavelength_px, ny)
    z = np.linspace(0, 2 * np.pi * nz / wavelength_px, nz)
    X, Y, Z = np.meshgrid(x, y, z, indexing='ij')

    field = field_fn(X, Y, Z)
    volume = (field > threshold).astype(np.uint8)
    volume = np.transpose(volume, (2, 1, 0))

    metadata = {
        'type': geometry_type,
        'threshold': threshold,
        'wavelength_px': wavelength_px,
        'porosity': float(np.mean(volume)),
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz},
    }
    return volume, metadata


class TestChannelPromotion:
    """Test 3D promotion for channel families."""
    
    def test_straight_channel_3d(self):
        """Test straight channel 3D generation."""
        params = {
            'num_channels': 3,
            'channel_width_fraction': 0.3
        }
        
        volume, metadata = channels3d.generate_straight_channel_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert volume.dtype == np.uint8
        assert np.any(volume == 1)  # Has fluid regions
        assert np.any(volume == 0)  # Has solid regions
        assert metadata['type'] == '3d_straight_channel'
        assert metadata['num_channels'] == 3
    
    def test_serpentine_channel_3d(self):
        """Test serpentine channel 3D generation."""
        params = {
            'channel_width_px': 10,
            'num_passes': 3
        }
        
        volume, metadata = channels3d.generate_serpentine_channel_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert np.any(volume == 1)
        assert metadata['type'] == '3d_serpentine_channel'
    
    def test_pin_fin_3d(self):
        """Test pin-fin 3D generation."""
        params = {
            'pin_diameter_px': 8,
            'nx_pins': 4,
            'ny_pins': 4
        }
        
        volume, metadata = channels3d.generate_pin_fin_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert np.any(volume == 1)
        assert np.any(volume == 0)
        assert metadata['type'] == '3d_pin_fin'

    def test_pin_fin_3d_matches_scalar_reference(self):
        """Vectorized pin-fin 3D generation matches scalar reference bit-for-bit."""
        cases = [
            ({'pin_diameter_px': 8, 'nx_pins': 4, 'ny_pins': 4}, 32),
            ({'pin_diameter_px': 7, 'nx_pins': 5, 'ny_pins': 3}, 30),
            ({'pin_diameter_px': 1, 'nx_pins': 3, 'ny_pins': 3}, 20),
            # Boundary-clipped pins (diameter exceeds half-pitch / touches borders)
            ({'pin_diameter_px': 14, 'nx_pins': 2, 'ny_pins': 2}, 20),
            # Overlapping pins
            ({'pin_diameter_px': 12, 'nx_pins': 6, 'ny_pins': 6}, 24),
        ]
        for params, resolution in cases:
            expected = _reference_pin_fin_3d_scalar(params, resolution)
            volume, metadata = channels3d.generate_pin_fin_3d(
                params, height_mm=2.5, resolution=resolution
            )

            assert volume.shape == expected.shape
            assert volume.dtype == np.uint8
            assert np.array_equal(volume, expected)
            assert metadata == {
                'type': '3d_pin_fin',
                'pin_diameter_px': int(params['pin_diameter_px']),
                'nx_pins': int(params['nx_pins']),
                'ny_pins': int(params['ny_pins']),
                'height_mm': 2.5,
                'resolution': resolution,
                'dimensions': {'nx': resolution, 'ny': resolution, 'nz': resolution},
            }

    def test_pin_fin_3d_writable_and_independent_slices(self):
        """Output volume must be writable, contiguous, and have independent Z slices."""
        params = {'pin_diameter_px': 6, 'nx_pins': 3, 'ny_pins': 3}
        volume, _ = channels3d.generate_pin_fin_3d(params, resolution=20)

        assert volume.dtype == np.uint8
        assert volume.flags.writeable
        assert volume.flags.c_contiguous

        original_z1 = volume[1].copy()
        volume[0, 0, 0] = 0 if volume[0, 0, 0] == 1 else 1
        assert np.array_equal(volume[1], original_z1)

    def test_pin_fin_3d_edge_cases(self):
        """Edge cases (zero/negative diameter, zero pins) match scalar reference."""
        edge_cases = [
            ({'pin_diameter_px': 0, 'nx_pins': 4, 'ny_pins': 4}, 20),
            ({'pin_diameter_px': -3, 'nx_pins': 4, 'ny_pins': 4}, 20),
            ({'pin_diameter_px': 8, 'nx_pins': 0, 'ny_pins': 4}, 20),
            ({'pin_diameter_px': 8, 'nx_pins': 4, 'ny_pins': 0}, 20),
            ({'pin_diameter_px': 8, 'nx_pins': 0, 'ny_pins': 0}, 20),
        ]

        for params, resolution in edge_cases:
            expected = _reference_pin_fin_3d_scalar(params, resolution)
            volume, _ = channels3d.generate_pin_fin_3d(params, resolution=resolution)

            assert volume.shape == (resolution, resolution, resolution)
            assert volume.dtype == np.uint8
            assert volume.flags.writeable
            assert np.array_equal(volume, expected)
            assert np.all(volume == 1)

    def test_pin_fin_3d_fast_on_100_cubed(self):
        """Vectorized pin-fin 3D generation runs quickly on a 100^3 grid."""
        params = {'pin_diameter_px': 8, 'nx_pins': 5, 'ny_pins': 5}

        # Warm up once, then time
        channels3d.generate_pin_fin_3d(params, resolution=100)

        t0 = time.perf_counter()
        volume, metadata = channels3d.generate_pin_fin_3d(params, resolution=100)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert volume.shape == (100, 100, 100)
        assert metadata['resolution'] == 100
        assert elapsed_ms < 50.0, f"Expected < 50 ms on 100^3 grid, took {elapsed_ms:.2f} ms"


class TestTPMSPromotion:
    """Test 3D promotion for TPMS families."""
    
    def test_gyroid_3d(self):
        """Test gyroid TPMS 3D generation."""
        params = {
            'threshold': 0.0,
            'wavelength_px': 20.0
        }
        
        volume, metadata = tpms3d.generate_gyroid_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert volume.dtype == np.uint8
        assert np.any(volume == 1)
        assert np.any(volume == 0)
        assert metadata['type'] == '3d_gyroid_tpms'
        assert 'porosity' in metadata
        assert 0 < metadata['porosity'] < 1
    
    def test_diamond_3d(self):
        """Test diamond TPMS 3D generation."""
        params = {
            'threshold': -0.15,
            'wavelength_px': 15.5
        }
        
        volume, metadata = tpms3d.generate_diamond_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert np.any(volume == 1)
        assert metadata['type'] == '3d_diamond_tpms'
        assert 'porosity' in metadata
    
    def test_primitive_3d(self):
        """Test primitive TPMS 3D generation."""
        params = {
            'threshold': 0.0,
            'wavelength_px': 20.0
        }
        
        volume, metadata = tpms3d.generate_primitive_3d(
            params, height_mm=2.0, resolution=50
        )
        
        assert volume.shape == (50, 50, 50)
        assert np.any(volume == 1)
        assert metadata['type'] == '3d_primitive_tpms'
        assert 'porosity' in metadata

    def test_tpms_3d_matches_meshgrid_reference(self):
        """Broadcasted 1D-trig TPMS generators match meshgrid reference bit-for-bit."""
        generators = [
            (
                tpms3d.generate_gyroid_3d,
                lambda X, Y, Z: (
                    np.sin(X) * np.cos(Y)
                    + np.sin(Y) * np.cos(Z)
                    + np.sin(Z) * np.cos(X)
                ),
                '3d_gyroid_tpms',
            ),
            (
                tpms3d.generate_diamond_3d,
                lambda X, Y, Z: (
                    np.sin(X) * np.sin(Y) * np.sin(Z)
                    + np.sin(X) * np.cos(Y) * np.cos(Z)
                    + np.cos(X) * np.sin(Y) * np.cos(Z)
                    + np.cos(X) * np.cos(Y) * np.sin(Z)
                ),
                '3d_diamond_tpms',
            ),
            (
                tpms3d.generate_primitive_3d,
                lambda X, Y, Z: np.cos(X) + np.cos(Y) + np.cos(Z),
                '3d_primitive_tpms',
            ),
        ]
        cases = [
            ({}, 2.0, 20),
            ({'threshold': 0.0, 'wavelength_px': 20.0}, 2.0, 32),
            ({'threshold': -0.15, 'wavelength_px': 15.5}, 2.5, 36),
            ({'threshold': 0.35, 'wavelength_px': 11.75}, 1.5, 29),
        ]
        for gen_fn, ref_field_fn, geometry_type in generators:
            for params, height_mm, resolution in cases:
                expected_vol, expected_meta = _reference_tpms_3d_meshgrid(
                    params, height_mm, resolution, ref_field_fn, geometry_type
                )
                volume, metadata = gen_fn(
                    params, height_mm=height_mm, resolution=resolution
                )

                assert volume.shape == (resolution, resolution, resolution)
                assert volume.dtype == np.uint8
                assert volume.flags.c_contiguous
                assert volume.flags.writeable
                assert np.array_equal(volume, expected_vol)
                assert metadata == expected_meta

    def test_tpms_3d_fast_on_100_cubed(self):
        """Broadcasted 1D-trig TPMS generators run quickly on a 100^3 grid."""
        params = {'threshold': -0.15, 'wavelength_px': 15.5}

        for name, gen_fn in (
            ('gyroid', tpms3d.generate_gyroid_3d),
            ('diamond', tpms3d.generate_diamond_3d),
            ('primitive', tpms3d.generate_primitive_3d),
        ):
            # Warm up once, then time
            gen_fn(params, resolution=100)

            t0 = time.perf_counter()
            volume, metadata = gen_fn(params, resolution=100)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert volume.shape == (100, 100, 100)
            assert volume.dtype == np.uint8
            assert volume.flags.c_contiguous
            assert metadata['resolution'] == 100
            assert elapsed_ms < 50.0, (
                f"Expected {name} < 50 ms on 100^3 grid, took {elapsed_ms:.2f} ms"
            )


class TestCandidatePromotion:
    """Test full candidate promotion."""
    
    def test_promote_diamond_candidate(self):
        """Test promoting a diamond_2d candidate."""
        candidate = {
            'rank': 1,
            'family': 'diamond_2d',
            'seed': 1000,
            'total_score': 2000.0,
            'params': {
                'threshold': -0.15,
                'wavelength_px': 15.5
            }
        }
        
        volume, metadata, error = promote.promote_candidate_to_3d(
            candidate, height_mm=2.0, resolution=30
        )
        
        assert error is None
        assert volume is not None
        assert volume.shape == (30, 30, 30)
        assert metadata['candidate_rank'] == 1
        assert metadata['candidate_family'] == 'diamond_2d'

    def test_promote_manifold_straight_channel_candidate(self):
        """Test promoting a manifold_straight_channel candidate with envelope kwargs."""
        candidate = {
            'rank': 1,
            'family': 'manifold_straight_channel',
            'seed': 42,
            'total_score': 1500.0,
            'params': {
                'num_channels': 20,
                'channel_width_fraction': 0.5,
            }
        }

        volume, metadata, error = promote.promote_candidate_to_3d(
            candidate,
            height_mm=4.0,
            resolution=40,
            baseplate_thickness_mm=1.0,
            top_cap_thickness_mm=1.0,
        )

        assert error is None
        assert volume is not None
        assert volume.shape == (40, 40, 40)
        assert metadata['type'] == '3d_manifold_straight_channel'
        assert metadata['candidate_family'] == 'manifold_straight_channel'
        assert metadata['baseplate_voxels'] == 10
        assert metadata['top_cap_voxels'] == 10
        assert np.all(volume[:10, :, :] == 0)
        assert np.all(volume[30:, :, :] == 0)
        assert np.any(volume[10:30, :, :] == 1)
    
    def test_promote_unsupported_family(self):
        """Test promoting unsupported family fails cleanly."""
        candidate = {
            'rank': 1,
            'family': 'unknown_family',
            'seed': 1000,
            'total_score': 2000.0,
            'params': {}
        }
        
        volume, metadata, error = promote.promote_candidate_to_3d(candidate)
        
        assert volume is None
        assert error is not None
        assert 'Unsupported family' in error
    
    def test_get_family_promotion_status(self):
        """Test getting promotion status for all families."""
        status = promote.get_family_promotion_status()
        
        assert 'diamond_2d' in status
        assert 'gyroid_2d' in status
        assert 'primitive_2d' in status
        assert 'straight_channel' in status
        assert 'manifold_straight_channel' in status
        
        assert status['diamond_2d']['supported'] is True
        assert status['diamond_2d']['method'] == '3d_implicit_tpms'
        assert status['manifold_straight_channel']['supported'] is True
    
    def test_deterministic_promotion(self):
        """Test that promotion is deterministic."""
        candidate = {
            'rank': 1,
            'family': 'diamond_2d',
            'seed': 1000,
            'total_score': 2000.0,
            'params': {
                'threshold': -0.15,
                'wavelength_px': 15.5
            }
        }
        
        volume1, _, _ = promote.promote_candidate_to_3d(candidate, resolution=30)
        volume2, _, _ = promote.promote_candidate_to_3d(candidate, resolution=30)
        
        assert np.array_equal(volume1, volume2)
