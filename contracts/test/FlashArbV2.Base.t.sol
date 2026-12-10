// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console2} from "forge-std/Test.sol";
import {FlashArbV2, IERC20} from "../src/FlashArbV2.sol";
import {Hop, IV3Pool, HopLib} from "../src/Hops.sol";

/*
  Runs on a LOCAL COPY (fork) of Base. Nothing touches the real chain.
  Run:  BASE_RPC=https://base-rpc.publicnode.com forge test --match-contract FlashArbV2BaseTest -vv
*/
contract FlashArbV2BaseTest is Test {
    address constant MORPHO = 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb;
    address constant BALANCER = 0xBA12222222228d8Ba445958a75a0704d566BF2C8;
    address constant V4_PM = 0x498581fF718922c3f8e6A244956aF099B2652b2b;
    address constant WETH = 0x4200000000000000000000000000000000000006;
    address constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    address constant CBBTC = 0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf;
    // pools (verified on-chain)
    address constant UNI3_WETH_USDC_05 = 0xd0b53D9277642d899DF5C87A3966A349A798F224;
    address constant UNI3_WETH_USDC_30 = 0x6c561B446416E1A00E8E93E221854d6eA4171372;
    address constant PCS3_WETH_USDC_01 = 0x72AB388E2E2F6FaceF59E3C3FA2C4E29011c2D38;
    address constant AERO_WETH_USDC = 0xcDAC0d6c6C59727a65F871236188350531885C43;
    address constant UNI3_WETH_CBBTC_05 = 0x7AeA2E8A3843516afa07293a10Ac8E49906dabD1;
    address constant UNI3_USDC_CBBTC_05 = 0xfBB6Eed8e7aa03B138556eeDaF5D271A5E1e43ef;

    FlashArbV2 bot;
    address constant RECEIVER = 0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f;

    function setUp() public {
        string memory rpc = vm.envOr("BASE_RPC", string("https://base-rpc.publicnode.com"));
        uint256 blk = vm.envOr("FORK_BLOCK", uint256(0));
        if (blk == 0) vm.createSelectFork(rpc); else vm.createSelectFork(rpc, blk);
        bot = new FlashArbV2(RECEIVER, MORPHO, BALANCER, V4_PM, WETH);
    }

    // ---- route builders
    function _v3(address pool, address tin, address tout) internal pure returns (Hop memory) {
        return Hop(1, pool, tin, tout, 0, 0, address(0));
    }
    function _aero(address pool, address tin, address tout) internal pure returns (Hop memory) {
        return Hop(2, pool, tin, tout, 0, 0, address(0));
    }
    /// Uniswap V4 native-ETH/USDC 0.05% pool (tickSpacing 10, no hooks)
    function _v4EthUsdc(bool ethIn) internal pure returns (Hop memory) {
        return ethIn ? Hop(3, address(0), address(0), USDC, 500, 10, address(0)) : Hop(3, address(0), USDC, address(0), 500, 10, address(0));
    }
    function _r2(Hop memory a, Hop memory b) internal pure returns (Hop[] memory r) { r = new Hop[](2); r[0] = a; r[1] = b; }
    function _r3(Hop memory a, Hop memory b, Hop memory c) internal pure returns (Hop[] memory r) { r = new Hop[](3); r[0] = a; r[1] = b; r[2] = c; }

    // ---- a "whale" (this test contract) dumps WETH into one V3 pool to create a price gap
    address private _payPool; address private _payToken;
    function _dumpWeth(address pool, uint256 amt) internal {
        deal(WETH, address(this), amt);
        bool zf = IV3Pool(pool).token0() == WETH;
        _payPool = pool; _payToken = WETH;
        IV3Pool(pool).swap(address(this), zf, int256(amt), zf ? HopLib.MIN_SQRT : HopLib.MAX_SQRT, "");
    }
    function _pay(int256 a0, int256 a1) internal { require(msg.sender == _payPool); IERC20(_payToken).transfer(msg.sender, uint256(a0 > 0 ? a0 : a1)); }
    function uniswapV3SwapCallback(int256 a0, int256 a1, bytes calldata) external { _pay(a0, a1); }
    function pancakeV3SwapCallback(int256 a0, int256 a1, bytes calldata) external { _pay(a0, a1); }

    // =========================================================== 1) no gap -> revert
    function test_Morpho_2step_RevertsWhenUnprofitable() public {
        vm.expectPartialRevert(FlashArbV2.NotProfitable.selector);
        bot.execute(0, USDC, 10_000e6, _r2(_v3(UNI3_WETH_USDC_05, USDC, WETH), _aero(AERO_WETH_USDC, WETH, USDC)), 0);
    }

    function test_Morpho_3step_withV4_RevertsWhenUnprofitable() public {
        // WETH -(V4 native ETH)-> USDC -(Uni V3)-> cbBTC -(Uni V3)-> WETH
        vm.expectPartialRevert(FlashArbV2.NotProfitable.selector);
        bot.execute(0, WETH, 2 ether, _r3(_v4EthUsdc(true), _v3(UNI3_USDC_CBBTC_05, USDC, CBBTC), _v3(UNI3_WETH_CBBTC_05, CBBTC, WETH)), 0);
    }

    // =========================================================== 2) simulated gap -> profit with 0% loan fee
    function test_Morpho_2step_ProfitAfterShock() public {
        _dumpWeth(PCS3_WETH_USDC_01, 30 ether);   // WETH now cheap on Pancake 0.01%
        uint256[5] memory sizes = [uint256(500e6), 2_000e6, 5_000e6, 10_000e6, 20_000e6];
        uint256 best; uint256 bestSize;
        for (uint256 i; i < sizes.length; i++) {
            uint256 snap = vm.snapshotState();
            try bot.execute(0, USDC, sizes[i], _r2(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v3(UNI3_WETH_USDC_30, WETH, USDC)), 0) {
                uint256 p = IERC20(USDC).balanceOf(address(bot));
                console2.log("Morpho 2-step: loan USDC", sizes[i] / 1e6, "profit (USDC x1e6)", p);
                if (p > best) (best, bestSize) = (p, sizes[i]);
            } catch { console2.log("Morpho 2-step: loan USDC", sizes[i] / 1e6, "reverted"); }
            vm.revertToState(snap);
        }
        assertGt(best, 0);
        uint256 g = gasleft();
        bot.execute(0, USDC, bestSize, _r2(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v3(UNI3_WETH_USDC_30, WETH, USDC)), 0);
        console2.log("GAS Morpho 2-step execute():", g - gasleft());
        console2.log("loan fee paid to Morpho: 0; profit kept (USDC x1e6):", IERC20(USDC).balanceOf(address(bot)));
        uint256 r0 = IERC20(USDC).balanceOf(RECEIVER);
        bot.sweep(USDC);
        assertEq(IERC20(USDC).balanceOf(RECEIVER) - r0, best);
        assertEq(IERC20(USDC).balanceOf(address(bot)), 0);
    }

    function test_Morpho_2step_withV4_ProfitAfterShock() public {
        _dumpWeth(PCS3_WETH_USDC_01, 30 ether);
        // buy cheap WETH on Pancake, sell it as native ETH in the Uniswap V4 ETH/USDC pool
        // (that V4 pool is thin on Base, so keep the size small)
        uint256 g = gasleft();
        bot.execute(0, USDC, 500e6, _r2(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v4EthUsdc(true)), 0);
        console2.log("GAS Morpho 2-step incl. V4 execute():", g - gasleft());
        console2.log("profit (USDC x1e6):", IERC20(USDC).balanceOf(address(bot)));
        assertGt(IERC20(USDC).balanceOf(address(bot)), 0);
    }

    function test_Morpho_3step_ProfitAfterShock() public {
        _dumpWeth(PCS3_WETH_USDC_01, 30 ether);
        // USDC -> WETH (cheap, Pancake) -> cbBTC (Uni V3) -> USDC (Uni V3)
        uint256 g = gasleft();
        bot.execute(0, USDC, 5_000e6, _r3(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v3(UNI3_WETH_CBBTC_05, WETH, CBBTC), _v3(UNI3_USDC_CBBTC_05, CBBTC, USDC)), 0);
        console2.log("GAS Morpho 3-step execute():", g - gasleft());
        console2.log("profit (USDC x1e6):", IERC20(USDC).balanceOf(address(bot)));
        assertGt(IERC20(USDC).balanceOf(address(bot)), 0);
    }

    function test_Balancer_2step_ProfitAfterShock() public {
        _dumpWeth(PCS3_WETH_USDC_01, 30 ether);
        uint256 avail = IERC20(USDC).balanceOf(BALANCER);
        uint256 loan = avail < 5_000e6 ? avail / 2 : 5_000e6;
        uint256 g = gasleft();
        bot.execute(1, USDC, loan, _r2(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v3(UNI3_WETH_USDC_30, WETH, USDC)), 0);
        console2.log("GAS Balancer 2-step execute():", g - gasleft());
        console2.log("Balancer loan USDC:", loan / 1e6, "profit (USDC x1e6):", IERC20(USDC).balanceOf(address(bot)));
        assertGt(IERC20(USDC).balanceOf(address(bot)), 0);
    }

    function test_MinProfitGuard() public {
        _dumpWeth(PCS3_WETH_USDC_01, 30 ether);
        vm.expectPartialRevert(FlashArbV2.NotProfitable.selector);
        bot.execute(0, USDC, 5_000e6, _r2(_v3(PCS3_WETH_USDC_01, USDC, WETH), _v3(UNI3_WETH_USDC_30, WETH, USDC)), 1_000_000e6);
    }

    // =========================================================== 3) safety guards
    function test_OnlyOwner() public {
        vm.startPrank(makeAddr("stranger"));
        vm.expectRevert(FlashArbV2.NotOwner.selector);
        bot.execute(0, USDC, 1e6, _r2(_v3(UNI3_WETH_USDC_05, USDC, WETH), _v3(UNI3_WETH_USDC_30, WETH, USDC)), 0);
        vm.expectRevert(FlashArbV2.NotOwner.selector);
        bot.sweep(USDC);
        vm.expectRevert(FlashArbV2.NotOwner.selector);
        bot.sweepETH();
        vm.stopPrank();
    }

    function test_ReceiverIsFixed() public {
        assertEq(bot.receiver(), RECEIVER);
        assertEq(bot.owner(), address(this));
        vm.expectRevert(FlashArbV2.ZeroReceiver.selector);
        new FlashArbV2(address(0), MORPHO, BALANCER, V4_PM, WETH);
        vm.deal(address(bot), 1 ether);
        uint256 r0 = RECEIVER.balance;
        bot.sweepETH();
        assertEq(RECEIVER.balance - r0, 1 ether);
    }

    function test_CallbacksRejectStrangers() public {
        vm.expectRevert(FlashArbV2.BadCallback.selector);
        bot.onMorphoFlashLoan(1, "");
        vm.prank(MORPHO); // even Morpho can't call it when we didn't start a loan
        vm.expectRevert(FlashArbV2.BadCallback.selector);
        bot.onMorphoFlashLoan(1, "");
        vm.expectRevert(FlashArbV2.BadCallback.selector);
        bot.uniswapV3SwapCallback(1, 0, "");
        vm.expectRevert(FlashArbV2.BadCallback.selector);
        bot.unlockCallback("");
    }
}
