// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import {Test, console2} from "forge-std/Test.sol";
import {FlashArbV2, IERC20} from "../src/FlashArbV2.sol";
import {Hop} from "../src/Hops.sol";

/// Replays one gap the scanner flagged, on a fork AT THAT BLOCK, with the real contract.
/// Driven by scanner2/replay.py (env vars). Skipped when REPLAY_HOPS is not set.
contract ReplayGapTest is Test {
    function test_ReplayFlaggedGap() public {
        bytes memory raw = vm.envOr("REPLAY_HOPS", bytes(""));
        if (raw.length == 0) { vm.skip(true); return; }
        vm.createSelectFork(vm.envString("BASE_RPC"), vm.envUint("REPLAY_BLOCK"));
        FlashArbV2 bot = new FlashArbV2(0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f, 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb, 0xBA12222222228d8Ba445958a75a0704d566BF2C8,
                                        0x498581fF718922c3f8e6A244956aF099B2652b2b, 0x4200000000000000000000000000000000000006);
        Hop[] memory hops = abi.decode(raw, (Hop[]));
        address token = vm.envAddress("REPLAY_TOKEN");
        uint256 amount = vm.envUint("REPLAY_AMOUNT");
        uint256 g = gasleft();
        try bot.execute(0, token, amount, hops, 0) {
            console2.log("RESULT ok gas", g - gasleft(), "profit raw", IERC20(token).balanceOf(address(bot)));
        } catch (bytes memory reason) {
            console2.log("RESULT reverted gas", g - gasleft());
            console2.logBytes(reason);
        }
    }
}
