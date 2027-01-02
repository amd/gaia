# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Tests for Hardware Advisor Agent.

Purpose: Verify that the Hardware Advisor Agent correctly provides hardware
information and model recommendations.
"""

from unittest.mock import MagicMock, patch

import pytest

from examples.hardware_advisor_agent import HardwareAdvisorAgent


class TestHardwareAdvisorAgent:
    """Test suite for Hardware Advisor Agent."""

    @pytest.fixture
    def mock_lemonade_client(self):
        """Mock Lemonade client for testing without real server."""
        with patch(
            "examples.hardware_advisor_agent.LemonadeClient"
        ) as mock_client_class:
            mock_client = MagicMock()
            mock_client.get_system_info.return_value = {
                "OS Version": "Ubuntu 22.04",
                "Processor": "AMD Ryzen 9 7940HS",
                "Physical Memory": "32.0 GB",
                "devices": {
                    "amd_npu": {"available": True, "name": "AMD Ryzen AI NPU"},
                },
            }
            mock_client.list_models.return_value = {
                "data": [
                    {
                        "id": "test-model-1",
                        "name": "Test Model 1",
                        "downloaded": True,
                        "labels": ["test"],
                    }
                ]
            }
            mock_client.get_model_info.return_value = {"size_gb": 5.0}
            mock_client_class.return_value = mock_client
            yield mock_client

    @pytest.fixture
    def agent(self, mock_lemonade_client):
        """Create Hardware Advisor Agent instance with mocked client."""
        agent = HardwareAdvisorAgent()
        return agent

    def test_agent_initialization(self, agent):
        """Test agent initializes correctly."""
        assert agent is not None
        assert agent.client is not None
        assert agent.max_steps == 50

    def test_get_hardware_info_tool_exists(self, agent):
        """Test that get_hardware_info tool is registered and callable."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        assert "get_hardware_info" in _TOOL_REGISTRY
        tool_func = _TOOL_REGISTRY["get_hardware_info"]["function"]
        assert callable(tool_func)

    def test_list_available_models_tool_exists(self, agent):
        """Test that list_available_models tool is registered and callable."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        assert "list_available_models" in _TOOL_REGISTRY
        tool_func = _TOOL_REGISTRY["list_available_models"]["function"]
        assert callable(tool_func)

    def test_recommend_models_tool_exists(self, agent):
        """Test that recommend_models tool is registered and callable."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        assert "recommend_models" in _TOOL_REGISTRY
        tool_func = _TOOL_REGISTRY["recommend_models"]["function"]
        assert callable(tool_func)

    def test_get_hardware_info_returns_success(self, agent, mock_lemonade_client):
        """Test get_hardware_info tool returns successful result."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        get_hardware_info = _TOOL_REGISTRY["get_hardware_info"]["function"]
        result = get_hardware_info()

        assert result["success"] is True
        assert "ram_gb" in result
        assert "amd_igpu" in result
        assert "amd_npu" in result
        assert result["ram_gb"] == 32.0

    def test_list_available_models_returns_success(self, agent, mock_lemonade_client):
        """Test list_available_models tool returns successful result."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        list_models = _TOOL_REGISTRY["list_available_models"]["function"]
        result = list_models()

        assert result["success"] is True
        assert "models" in result
        assert len(result["models"]) > 0
        assert result["models"][0]["id"] == "test-model-1"

    def test_recommend_models_returns_success(self, agent, mock_lemonade_client):
        """Test recommend_models tool returns successful result."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        recommend_models = _TOOL_REGISTRY["recommend_models"]["function"]
        result = recommend_models(ram_gb=32.0, gpu_memory_mb=8192)

        assert result["success"] is True
        assert "recommendations" in result
        assert "constraints" in result


class TestHardwareAdvisorAgentToolImplementation:
    """Test tool implementation details."""

    @pytest.fixture
    def mock_lemonade_client(self):
        """Mock Lemonade client."""
        with patch(
            "examples.hardware_advisor_agent.LemonadeClient"
        ) as mock_client_class:
            mock_client = MagicMock()
            mock_client.get_system_info.return_value = {
                "OS Version": "Linux",
                "Processor": "AMD",
                "Physical Memory": "64.0 GB",
                "devices": {
                    "amd_npu": {"available": True, "name": "Test NPU"},
                },
            }
            mock_client.list_models.return_value = {
                "data": [
                    {
                        "id": "model-1",
                        "name": "Model 1",
                        "downloaded": True,
                        "labels": [],
                    },
                    {
                        "id": "model-2",
                        "name": "Model 2",
                        "downloaded": False,
                        "labels": [],
                    },
                ]
            }
            mock_client.get_model_info.return_value = {"size_gb": 10.0}
            mock_client_class.return_value = mock_client
            yield mock_client

    @pytest.fixture
    def agent(self, mock_lemonade_client):
        """Create agent instance."""
        return HardwareAdvisorAgent()

    def test_get_hardware_info_includes_all_components(self, agent):
        """Test get_hardware_info returns all expected hardware components."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        get_hw = _TOOL_REGISTRY["get_hardware_info"]["function"]
        result = get_hw()

        assert "os" in result
        assert "processor" in result
        assert "ram_gb" in result
        assert "amd_igpu" in result
        assert "amd_npu" in result

    def test_recommend_models_respects_memory_constraints(self, agent):
        """Test recommend_models filters by available RAM."""
        from gaia.agents.base.tools import _TOOL_REGISTRY

        recommend = _TOOL_REGISTRY["recommend_models"]["function"]

        # Low RAM scenario - should only recommend small models
        result = recommend(ram_gb=8.0, gpu_memory_mb=0)

        # Check that constraints are applied
        assert result["constraints"]["available_ram_gb"] == 8.0
        # Max model size should be ~70% of RAM
        assert result["constraints"]["max_model_size_gb"] == pytest.approx(5.6, rel=0.1)


class TestLinuxGpuMemory:
    """lspci names a GPU without its memory; Lemonade's report fills it in (#9934)."""

    LSPCI = "03:00.0 VGA compatible controller: AMD Radeon RX 7900 XTX\n"

    def _hardware(self, devices):
        from gaia.agents.base.tools import _TOOL_REGISTRY

        with patch("examples.hardware_advisor_agent.LemonadeClient") as cls:
            client = MagicMock()
            client.get_system_info.return_value = {
                "OS Version": "Linux",
                "Processor": "AMD",
                "Physical Memory": "64.0 GB",
                "devices": devices,
            }
            cls.return_value = client
            HardwareAdvisorAgent()
            lspci = MagicMock(returncode=0, stdout=self.LSPCI)
            with (
                patch("platform.system", return_value="Linux"),
                patch("subprocess.run", return_value=lspci),
            ):
                return _TOOL_REGISTRY["get_hardware_info"]["function"]()

    def test_reported_gpu_memory_is_used(self):
        result = self._hardware(
            {
                "amd_dgpu": [
                    {"name": "AMD Radeon RX 7900 XTX", "available": True, "vram_gb": 24}
                ]
            }
        )
        gpu = result["amd_igpu"]
        assert gpu["available"] is True
        assert gpu["memory_mb"] == 24 * 1024
        assert gpu["memory_source"] not in (None, "System RAM")

    def test_missing_gpu_memory_is_reported_as_unknown(self):
        result = self._hardware({"amd_npu": {"available": True, "name": "NPU"}})
        gpu = result["amd_igpu"]
        assert gpu["available"] is True
        assert gpu["memory_mb"] == 0
        assert gpu["memory_source"] is None

    def test_memory_is_named_after_the_gpu_lemonade_measured(self):
        """Fit is checked on the discrete card llama.cpp loads on, not the iGPU."""
        result = self._hardware(
            {
                "amd_gpu": [
                    {
                        "name": "AMD Radeon 8060S Graphics",
                        "available": True,
                        "integrated": True,
                        "vram_gb": 0.5,
                        "virtual_mem_gb": 62.5,
                    },
                    {
                        "name": "AMD Radeon RX 7900 XTX",
                        "available": True,
                        "integrated": False,
                        "vram_gb": 24,
                    },
                ]
            }
        )
        gpu = result["amd_igpu"]
        assert gpu["name"] == "AMD Radeon RX 7900 XTX"
        assert gpu["memory_gb"] == 24.0
        assert [(g["name"], g["memory_gb"]) for g in result["gpus"]] == [
            ("AMD Radeon 8060S Graphics", 63.0),
            ("AMD Radeon RX 7900 XTX", 24.0),
        ]
        assert result["gpu_error"] is None

    def test_an_unnamed_igpu_beside_a_named_card_shows_the_cards_memory(self):
        """The iGPU's 63 GB must not be shown under lspci's 7900 XTX name."""
        result = self._hardware(
            {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": True,
                        "vram_gb": 0.5,
                        "virtual_mem_gb": 62.5,
                    },
                    {
                        "name": "AMD Radeon RX 7900 XTX",
                        "available": True,
                        "integrated": False,
                        "vram_gb": 24,
                    },
                ]
            }
        )
        gpu = result["amd_igpu"]
        assert gpu["name"] == "AMD Radeon RX 7900 XTX"
        assert gpu["memory_mb"] == 24 * 1024
        assert gpu["memory_source"] == "AMD GPU"
        assert [(g["name"], g["memory_gb"]) for g in result["gpus"]] == [
            ("AMD GPU", 63.0),
            ("AMD Radeon RX 7900 XTX", 24.0),
        ]

    def test_an_unnamed_gpu_leaves_its_memory_unknown(self):
        result = self._hardware({"amd_dgpu": [{"available": True, "vram_gb": 24}]})
        gpu = result["amd_igpu"]
        assert gpu["name"] == "AMD Radeon RX 7900 XTX"  # lspci's, with no memory
        assert gpu["memory_mb"] == 0
        assert gpu["memory_source"] is None
        assert result["gpus"] == [
            {"name": "AMD GPU", "integrated": False, "memory_gb": 24.0}
        ]

    def test_an_unreadable_report_says_why(self):
        result = self._hardware({"amd_dgpu": [{"name": "X", "available": True}]})
        assert result["gpus"] == [{"name": "X", "integrated": False, "memory_gb": None}]
        assert "memory" in result["gpu_error"]
        assert result["amd_igpu"]["memory_source"] is None


class TestWindowsGpuMemory:
    """AdapterRAM is only a fallback for the memory Lemonade measured (#12243)."""

    IGPU = "AMD Radeon(TM) 890M Graphics"

    def _igpu(self, devices):
        from gaia.agents.base.tools import _TOOL_REGISTRY

        with patch("examples.hardware_advisor_agent.LemonadeClient") as cls:
            cls.return_value.get_system_info.return_value = {
                "OS Version": "Windows 11",
                "Physical Memory": "32.0 GB",
                "devices": devices,
            }
            HardwareAdvisorAgent()
            adapter_ram = f'"Name","AdapterRAM"\n"{self.IGPU}","{512 * 1024**2}"\n'
            with (
                patch("platform.system", return_value="Windows"),
                patch(
                    "subprocess.run",
                    return_value=MagicMock(returncode=0, stdout=adapter_ram),
                ),
            ):
                result = _TOOL_REGISTRY["get_hardware_info"]["function"]()
        return result["amd_igpu"], result["gpus"]

    def test_measured_memory_wins(self):
        igpu, gpus = self._igpu(
            {
                "amd_gpu": [
                    {
                        "name": self.IGPU,
                        "available": True,
                        "integrated": True,
                        "vram_gb": 0.5,
                        "virtual_mem_gb": 15.43,
                    }
                ]
            }
        )
        assert igpu["memory_gb"] == gpus[0]["memory_gb"] == 15.93
        assert igpu["memory_source"] == "AMD iGPU"

    def test_adapter_ram_is_used_when_nothing_was_measured(self):
        igpu, _ = self._igpu({})
        assert (igpu["memory_mb"], igpu["memory_source"]) == (512, "detected")
