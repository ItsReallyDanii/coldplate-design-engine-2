"""Tests for Stage 3 validation."""

import pytest
import numpy as np
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from stage3_geometry import validate


class TestGeometryValidation:
    """Test geometry validation functions."""
    
    def create_test_volume(self, shape=(50, 50, 50), porosity=0.5):
        """Create a simple test volume."""
        rng = np.random.default_rng(42)
        volume = (rng.random(shape) < porosity).astype(np.uint8)
        return volume
    
    def create_connected_volume(self, shape=(50, 50, 50)):
        """Create a volume with guaranteed connected fluid region."""
        volume = np.zeros(shape, dtype=np.uint8)
        # Create a single channel through the middle
        nz, ny, nx = shape
        volume[:, ny//4:3*ny//4, nx//4:3*nx//4] = 1
        return volume
    
    def test_check_connectivity_single_component(self):
        """Test connectivity check with single component."""
        volume = self.create_connected_volume((30, 30, 30))
        
        result = validate.check_connectivity(volume)
        
        assert result['is_connected'] is True
        assert result['num_fluid_components'] == 1
        assert result['largest_component_fraction'] == 1.0
    
    def test_check_connectivity_multiple_components(self):
        """Test connectivity check with multiple components."""
        volume = np.zeros((30, 30, 30), dtype=np.uint8)
        # Create two disconnected regions
        volume[5:15, 5:15, 5:15] = 1
        volume[20:25, 20:25, 20:25] = 1
        
        result = validate.check_connectivity(volume)
        
        assert result['is_connected'] is False
        assert result['num_fluid_components'] == 2
    
    def test_check_solid_connectivity(self):
        """Test solid connectivity check."""
        volume = self.create_connected_volume((30, 30, 30))
        
        result = validate.check_solid_connectivity(volume)
        
        assert 'num_solid_components' in result
        assert 'solid_is_connected' in result
    
    def test_estimate_minimum_feature_size(self):
        """Test minimum feature size estimation."""
        volume = self.create_connected_volume((30, 30, 30))
        
        result = validate.estimate_minimum_feature_size(volume, voxel_size=0.1)
        
        assert 'min_channel_diameter_mm' in result
        assert 'min_wall_thickness_mm' in result
        assert result['min_channel_diameter_mm'] > 0
    
    def test_check_bounding_box(self):
        """Test bounding box check."""
        volume = np.zeros((50, 40, 30), dtype=np.uint8)
        
        result = validate.check_bounding_box(volume, voxel_size=0.1)
        
        assert result['dimensions_voxels']['nx'] == 30
        assert result['dimensions_voxels']['ny'] == 40
        assert result['dimensions_voxels']['nz'] == 50
        assert result['dimensions_mm']['x'] == 3.0
        assert result['dimensions_mm']['y'] == 4.0
        assert result['dimensions_mm']['z'] == 5.0
    
    def test_validate_geometry_pass(self):
        """Test geometry validation that should pass."""
        volume = self.create_connected_volume((50, 50, 50))
        
        is_valid, results, errors = validate.validate_geometry(
            volume, voxel_size=0.1, min_feature_size_mm=0.1, require_connected=True
        )
        
        assert is_valid is True
        assert len(errors) == 0
        assert 'porosity' in results
        assert 'connectivity' in results
        assert 'feature_sizes' in results
    
    def test_validate_geometry_fail_connectivity(self):
        """Test geometry validation that fails connectivity."""
        volume = np.zeros((30, 30, 30), dtype=np.uint8)
        # Create two disconnected regions
        volume[5:10, 5:10, 5:10] = 1
        volume[20:25, 20:25, 20:25] = 1
        
        is_valid, results, errors = validate.validate_geometry(
            volume, voxel_size=0.1, require_connected=True
        )
        
        assert is_valid is False
        assert len(errors) > 0
        assert any('not connected' in err for err in errors)
    
    def test_validate_geometry_fail_porosity(self):
        """Test geometry validation that fails porosity check."""
        # All solid
        volume = np.zeros((30, 30, 30), dtype=np.uint8)
        
        is_valid, results, errors = validate.validate_geometry(volume)
        
        assert is_valid is False
        assert any('porosity' in err for err in errors)
    
    def test_check_stl_export_feasible_small(self):
        """Test STL export feasibility for small volume."""
        volume = self.create_connected_volume((20, 20, 20))
        
        is_feasible, message = validate.check_stl_export_feasible(
            volume, max_triangles=100000
        )
        
        assert is_feasible is True
        assert 'triangles' in message.lower()
    
    def test_check_stl_export_feasible_large(self):
        """Test STL export feasibility for large volume."""
        volume = self.create_connected_volume((100, 100, 100))
        
        is_feasible, message = validate.check_stl_export_feasible(
            volume, max_triangles=1000
        )
        
        # Should fail due to too many triangles
        assert is_feasible is False
        assert 'Too many' in message


class TestConnectivityParityAndLabelReuse:
    """Parity, edge-case, and label-reuse tests for Stage 3 validation."""

    @staticmethod
    def _make_islands(shape, n_islands, island_size=2, step=4):
        """Create a 3D binary volume containing n_islands disconnected cubes."""
        volume = np.zeros(shape, dtype=np.uint8)
        nz, ny, nx = shape
        count = 0
        for z in range(1, nz - island_size, step):
            for y in range(1, ny - island_size, step):
                for x in range(1, nx - island_size, step):
                    if count >= n_islands:
                        return volume
                    volume[z:z + island_size, y:y + island_size, x:x + island_size] = 1
                    count += 1
        return volume

    @staticmethod
    def _reference_connectivity_stats(mask):
        """Reference O(K * N) per-label component statistics."""
        from scipy import ndimage

        labeled, num_components = ndimage.label(mask)
        if num_components > 0:
            sizes = [int(np.sum(labeled == i)) for i in range(1, num_components + 1)]
            largest = max(sizes)
            fraction = largest / int(np.sum(mask > 0))
        else:
            largest = 0
            fraction = 0
        return num_components, largest, fraction

    def test_empty_volume_edge_cases(self):
        """All-solid volume returns zero sizes/fractions without division errors."""
        volume = np.zeros((16, 16, 16), dtype=np.uint8)

        fluid_conn = validate.check_connectivity(volume)
        assert fluid_conn == {
            'num_fluid_components': 0,
            'largest_component_size': 0,
            'largest_component_fraction': 0,
            'is_connected': False,
        }

        solid_conn = validate.check_solid_connectivity(volume)
        assert solid_conn['num_solid_components'] == 1
        assert solid_conn['largest_solid_component_size'] == volume.size
        assert solid_conn['largest_solid_component_fraction'] == pytest.approx(1.0)
        assert solid_conn['solid_is_connected'] is True

        io_conn = validate.check_inlet_outlet_connectivity(volume)
        assert io_conn == {
            'inlet_fluid_voxels': 0,
            'outlet_fluid_voxels': 0,
            'num_fluid_components': 0,
            'inlet_outlet_connected': False,
            'is_single_continuous_path': False,
        }

        is_valid, results, errors = validate.validate_geometry(
            volume, require_connected=True, require_inlet_outlet_connected=True
        )
        assert is_valid is False
        assert results['connectivity'] == fluid_conn
        assert results['solid_connectivity'] == solid_conn
        assert results['inlet_outlet_connectivity'] == io_conn
        assert any('porosity' in e for e in errors)

    def test_all_fluid_volume_edge_cases(self):
        """All-fluid volume handles zero solid components without errors."""
        volume = np.ones((16, 16, 16), dtype=np.uint8)

        fluid_conn = validate.check_connectivity(volume)
        assert fluid_conn['num_fluid_components'] == 1
        assert fluid_conn['largest_component_size'] == volume.size
        assert fluid_conn['largest_component_fraction'] == pytest.approx(1.0)
        assert fluid_conn['is_connected'] is True

        solid_conn = validate.check_solid_connectivity(volume)
        assert solid_conn == {
            'num_solid_components': 0,
            'largest_solid_component_size': 0,
            'largest_solid_component_fraction': 0,
            'solid_is_connected': False,
        }

        io_conn = validate.check_inlet_outlet_connectivity(volume)
        assert io_conn == {
            'inlet_fluid_voxels': 16 * 16,
            'outlet_fluid_voxels': 16 * 16,
            'num_fluid_components': 1,
            'inlet_outlet_connected': True,
            'is_single_continuous_path': True,
        }

        is_valid, results, errors = validate.validate_geometry(
            volume, require_connected=True, require_inlet_outlet_connected=True
        )
        assert is_valid is False
        assert results['connectivity'] == fluid_conn
        assert results['solid_connectivity'] == solid_conn
        assert results['inlet_outlet_connectivity'] == io_conn
        assert any('porosity' in e for e in errors)

    def test_single_component_inlet_to_outlet_parity(self):
        """Single channel connecting inlet to outlet matches reference metrics."""
        volume = np.zeros((20, 20, 20), dtype=np.uint8)
        volume[6:14, 6:14, :] = 1

        fluid_conn = validate.check_connectivity(volume)
        solid_conn = validate.check_solid_connectivity(volume)
        io_conn = validate.check_inlet_outlet_connectivity(volume)

        ref_f = self._reference_connectivity_stats(volume > 0)
        ref_s = self._reference_connectivity_stats((1 - volume) > 0)

        assert fluid_conn['num_fluid_components'] == ref_f[0] == 1
        assert fluid_conn['largest_component_size'] == ref_f[1] == 8 * 8 * 20
        assert fluid_conn['largest_component_fraction'] == pytest.approx(ref_f[2])
        assert fluid_conn['is_connected'] is True

        assert solid_conn['num_solid_components'] == ref_s[0] == 1
        assert solid_conn['largest_solid_component_size'] == ref_s[1]
        assert solid_conn['largest_solid_component_fraction'] == pytest.approx(ref_s[2])
        assert solid_conn['solid_is_connected'] is True

        assert io_conn['inlet_fluid_voxels'] == 64
        assert io_conn['outlet_fluid_voxels'] == 64
        assert io_conn['num_fluid_components'] == 1
        assert io_conn['inlet_outlet_connected'] is True
        assert io_conn['is_single_continuous_path'] is True

    def test_multi_component_fluid_and_solid_parity(self):
        """100+ disconnected fluid/solid islands match reference counts exactly."""
        fluid_islands = self._make_islands((32, 32, 32), n_islands=125)
        # Enlarge one island so the largest component is strictly bigger than the rest
        fluid_islands[1:4, 1:4, 1:4] = 1

        # Fluid islands parity
        fluid_conn = validate.check_connectivity(fluid_islands)
        ref_f = self._reference_connectivity_stats(fluid_islands > 0)
        assert fluid_conn['num_fluid_components'] == ref_f[0]
        assert fluid_conn['num_fluid_components'] >= 100
        assert fluid_conn['largest_component_size'] == ref_f[1] == 27
        assert fluid_conn['largest_component_fraction'] == pytest.approx(ref_f[2])
        assert fluid_conn['is_connected'] is False

        # Solid islands parity (invert so solid has 100+ disconnected islands)
        solid_islands = (1 - fluid_islands).astype(np.uint8)
        solid_conn = validate.check_solid_connectivity(solid_islands)
        ref_s = self._reference_connectivity_stats((1 - solid_islands) > 0)
        assert solid_conn['num_solid_components'] == ref_s[0]
        assert solid_conn['num_solid_components'] >= 100
        assert solid_conn['largest_solid_component_size'] == ref_s[1] == 27
        assert solid_conn['largest_solid_component_fraction'] == pytest.approx(ref_s[2])
        assert solid_conn['solid_is_connected'] is False

        # Validate geometry matches standalone helper outputs
        _, results, _ = validate.validate_geometry(fluid_islands, require_connected=False)
        assert results['connectivity'] == fluid_conn
        assert results['inlet_outlet_connectivity'] == validate.check_inlet_outlet_connectivity(fluid_islands)
        assert results['solid_connectivity'] == validate.check_solid_connectivity(fluid_islands)

    def test_validate_geometry_reuses_fluid_labels(self):
        """validate_geometry runs ndimage.label once for fluid and once for solid (2 total)."""
        from unittest.mock import patch
        from scipy import ndimage

        volume = np.zeros((24, 24, 24), dtype=np.uint8)
        volume[6:18, 6:18, :] = 1

        with patch.object(validate.ndimage, 'label', wraps=ndimage.label) as mock_label:
            is_valid, results, errors = validate.validate_geometry(
                volume,
                voxel_size=0.25,
                min_feature_size_mm=0.5,
                require_connected=True,
                require_inlet_outlet_connected=True,
            )

        assert is_valid is True
        assert errors == []
        assert mock_label.call_count == 2
        assert results['connectivity'] == validate.check_connectivity(volume)
        assert results['inlet_outlet_connectivity'] == validate.check_inlet_outlet_connectivity(volume)

    def test_multi_component_64cubed_scaling(self):
        """Multi-component 64^3 volume validates cleanly with O(N) component sizing."""
        volume = self._make_islands((64, 64, 64), n_islands=200)

        fluid_conn = validate.check_connectivity(volume)
        assert fluid_conn['num_fluid_components'] == 200
        assert fluid_conn['largest_component_size'] == 8
        assert fluid_conn['largest_component_fraction'] == pytest.approx(1.0 / 200.0)
        assert fluid_conn['is_connected'] is False

        solid_islands = (1 - volume).astype(np.uint8)
        solid_conn = validate.check_solid_connectivity(solid_islands)
        assert solid_conn['num_solid_components'] == 200
        assert solid_conn['largest_solid_component_size'] == 8
        assert solid_conn['largest_solid_component_fraction'] == pytest.approx(1.0 / 200.0)
        assert solid_conn['solid_is_connected'] is False

