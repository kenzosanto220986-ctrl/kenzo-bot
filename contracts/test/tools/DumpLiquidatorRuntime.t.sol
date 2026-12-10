// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "forge-std/Test.sol";
import "../../src/FlashLiquidator.sol";
/// Prints the runtime bytecode of FlashLiquidator with owner = 0x...5151 (immutables baked in),
/// used only for state-override injection in dry-run simulations. Nothing is deployed on-chain.
contract DumpLiquidatorRuntime is Test {
    function test_dumpRuntime() public {
        vm.prank(address(0x5151));
        FlashLiquidator l = new FlashLiquidator(0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f, 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb, 0xBA12222222228d8Ba445958a75a0704d566BF2C8,
            0xA238Dd80C259a72e81d7e4664a9801593F98d1c5, 0x498581fF718922c3f8e6A244956aF099B2652b2b, 0x4200000000000000000000000000000000000006);
        assertEq(l.owner(), address(0x5151));
        emit log_bytes(address(l).code);
    }
}
