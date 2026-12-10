// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console2} from "forge-std/Test.sol";
import {FlashLiquidator, MarketParams, IERC20} from "../src/FlashLiquidator.sol";
import {Hop} from "../src/Hops.sol";

/*
  Replays REAL Base liquidations on a LOCAL fork at the block BEFORE the real liquidator
  did them, i.e. we "front-run" them in a sandbox. Nothing touches the real chain.
  Run:  BASE_RPC=https://base-rpc.publicnode.com forge test --match-contract FlashLiquidatorBaseTest -vv
*/
interface IMorphoView {
    function position(bytes32 id, address user) external view returns (uint256, uint128, uint128);
}

contract FlashLiquidatorBaseTest is Test {
    address constant MORPHO = 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb;
    address constant BALANCER = 0xBA12222222228d8Ba445958a75a0704d566BF2C8;
    address constant AAVE = 0xA238Dd80C259a72e81d7e4664a9801593F98d1c5;
    address constant V4_PM = 0x498581fF718922c3f8e6A244956aF099B2652b2b;
    address constant WETH = 0x4200000000000000000000000000000000000006;
    address constant USDC = 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913;
    address constant CBBTC = 0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf;
    address constant UNI3_USDC_CBBTC_05 = 0xfBB6Eed8e7aa03B138556eeDaF5D271A5E1e43ef;
    address constant UNI3_WETH_USDC_05 = 0xd0b53D9277642d899DF5C87A3966A349A798F224;
    address constant MW_USDC = 0xEdc817A28E8B93B03976FBd4a3dDBc9f7D176c22;
    address constant MW_WETH = 0x628ff693426583D9a7FB391E54366292F509D457;

    // ---- real liquidation #1: Morpho Blue cbBTC/USDC (lltv 86%), tx 0xc0e3d0df...6c2c, block 65502081
    bytes32 constant MKT = 0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836;
    uint256 constant M_BLOCK = 65502081;
    address constant M_BORROWER = 0xB2AbFDbE20d3e26D9BaB82e89cd7798c5a9eF5BF;
    uint256 constant M_SEIZED = 18049705;          // 0.18049705 cbBTC, what the real liquidator seized (repaid 9,332.23 USDC)
    address constant M_HEALTHY = 0x836D3Fc430894459233Fc590B229fC0658BE7312; // has a position in the same market, liquidated only weeks later

    // ---- real liquidation #2: Aave V3 cbBTC collateral / USDC debt, tx 0x7a17203d...9591, block 66428979
    uint256 constant A_BLOCK = 66428979;
    address constant A_USER = 0x4df374b07f62575dBC54F3B2C6D778a0802649f4;
    uint256 constant A_DEBT = 1045381523;           // 1,045.38 USDC

    // ---- real liquidation #3: Moonwell cbBTC collateral / USDC debt, tx 0x319d8f30...bb20, block 57520459
    uint256 constant W_BLOCK = 57520459;
    address constant W_BORROWER2 = 0x9aB538c106c9aC3398C91c0bf72DeD19791A5028;
    uint256 constant W_REPAY2 = 1630983737;         // 1,630.98 USDC
    address constant MW_CBBTC = 0xF877ACaFA28c19b96727966690b2f44d35aD5976;
    // ---- real liquidation #4: Moonwell WETH collateral / USDC debt, tx 0xfd463d89...4773, block 66648461.
    //      mWETH was 100% borrowed out (0.00000065 WETH cash), so the seized mWETH cannot be redeemed:
    //      a zero-capital bot must skip it (the real winner had to hold the mTokens).
    uint256 constant W_NOCASH_BLOCK = 66648461;
    address constant W_BORROWER = 0x609e8b1DE45ccE50784D401810900d5EE3c32e54;
    uint256 constant W_REPAY = 1260541558;          // 1,260.54 USDC

    FlashLiquidator liq;
    address constant RECEIVER = 0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f;
    string rpc;

    function _fork(uint256 blk) internal {
        rpc = vm.envOr("BASE_RPC", string("https://base-rpc.publicnode.com"));
        vm.createSelectFork(rpc, blk);
        liq = new FlashLiquidator(RECEIVER, MORPHO, BALANCER, AAVE, V4_PM, WETH);
    }
    function _mp() internal pure returns (MarketParams memory) {
        return MarketParams(USDC, CBBTC, 0x663BECd10daE6C4A3Dcd89F1d76c1174199639B9, 0x46415998764C29aB2a25CbeA6254146D50D22687, 0.86e18);
    }
    function _v3(address pool, address tin, address tout) internal pure returns (Hop memory) { return Hop(1, pool, tin, tout, 0, 0, address(0)); }
    function _r1(Hop memory a) internal pure returns (Hop[] memory r) { r = new Hop[](1); r[0] = a; }
    function _cbbtcToUsdc() internal pure returns (Hop[] memory) { return _r1(_v3(UNI3_USDC_CBBTC_05, CBBTC, USDC)); }
    function _wethToUsdc() internal pure returns (Hop[] memory) { return _r1(_v3(UNI3_WETH_USDC_05, WETH, USDC)); }

    // ============================================================ Morpho Blue
    function test_Morpho_ReplayRealLiquidation_Profits() public {
        _fork(M_BLOCK - 1);
        (, uint128 sharesBefore,) = IMorphoView(MORPHO).position(MKT, M_BORROWER);
        uint256 g = gasleft();
        liq.liquidateMorpho(_mp(), M_BORROWER, M_SEIZED, 0, _cbbtcToUsdc(), 1e6);   // demand at least $1
        uint256 used = g - gasleft();
        uint256 profit = IERC20(USDC).balanceOf(address(liq));
        (, uint128 sharesAfter,) = IMorphoView(MORPHO).position(MKT, M_BORROWER);
        console2.log("Morpho replay: profit USDC (6dp) =", profit);
        console2.log("Morpho replay: gas used =", used);
        assertGt(profit, 1e6);
        assertLt(sharesAfter, sharesBefore);
        assertEq(IERC20(CBBTC).balanceOf(address(liq)), 0, "all collateral sold");
    }
    function test_Morpho_RevertsWhenMinProfitTooHigh() public {
        _fork(M_BLOCK - 1);
        vm.expectPartialRevert(FlashLiquidator.NotProfitable.selector);
        liq.liquidateMorpho(_mp(), M_BORROWER, M_SEIZED, 0, _cbbtcToUsdc(), 100_000e6);
    }
    function test_Morpho_RevertsOnHealthyPosition() public {
        _fork(M_BLOCK - 1);
        vm.expectRevert(bytes("position is healthy"));
        liq.liquidateMorpho(_mp(), M_HEALTHY, 1000, 0, _cbbtcToUsdc(), 0);
    }
    function test_Morpho_RevertsOnBadRoute() public {
        _fork(M_BLOCK - 1);
        vm.expectRevert(FlashLiquidator.BadRoute.selector);
        liq.liquidateMorpho(_mp(), M_BORROWER, M_SEIZED, 0, _wethToUsdc(), 0);   // route starts with the wrong token
    }
    function test_OnlyOwner_And_CallbackGuards() public {
        _fork(M_BLOCK - 1);
        vm.prank(address(0xBAD));
        vm.expectRevert(FlashLiquidator.NotOwner.selector);
        liq.liquidateMorpho(_mp(), M_BORROWER, M_SEIZED, 0, _cbbtcToUsdc(), 0);
        vm.prank(address(0xBAD));
        vm.expectRevert(FlashLiquidator.NotOwner.selector);
        liq.sweep(USDC);
        // a stranger (or Morpho outside our own call) cannot trigger the callbacks
        vm.expectRevert(bytes4(keccak256("BadCallback()")));
        liq.onMorphoLiquidate(1, abi.encode(USDC, _cbbtcToUsdc()));
        vm.prank(MORPHO);
        vm.expectRevert(bytes4(keccak256("BadCallback()")));
        liq.onMorphoLiquidate(1, abi.encode(USDC, _cbbtcToUsdc()));
        vm.prank(MORPHO);
        vm.expectRevert(bytes4(keccak256("BadCallback()")));
        liq.onMorphoFlashLoan(1, "");
    }
    function test_Withdraw_OwnerOnly_Works() public {
        _fork(M_BLOCK - 1);
        liq.liquidateMorpho(_mp(), M_BORROWER, M_SEIZED, 0, _cbbtcToUsdc(), 0);
        uint256 p = IERC20(USDC).balanceOf(address(liq));
        uint256 r0 = IERC20(USDC).balanceOf(RECEIVER);
        liq.sweep(USDC);
        assertEq(liq.receiver(), RECEIVER);
        assertEq(IERC20(USDC).balanceOf(RECEIVER) - r0, p);
        assertEq(IERC20(USDC).balanceOf(address(liq)), 0);
    }

    // ============================================================ Aave V3 (0% Morpho flash loan)
    function test_Aave_ReplayRealLiquidation_MorphoFlash_Profits() public {
        _fork(A_BLOCK - 1);
        uint256 g = gasleft();
        liq.liquidateAave(0, CBBTC, USDC, A_USER, A_DEBT, _cbbtcToUsdc(), 1e6);
        uint256 used = g - gasleft();
        uint256 profit = IERC20(USDC).balanceOf(address(liq));
        console2.log("Aave replay (Morpho 0% loan): profit USDC (6dp) =", profit);
        console2.log("Aave replay: gas used =", used);
        assertGt(profit, 1e6);
    }
    function test_Aave_ReplayRealLiquidation_BalancerFlash_Profits() public {
        _fork(A_BLOCK - 1);
        if (IERC20(USDC).balanceOf(BALANCER) < A_DEBT) { console2.log("Balancer has too little USDC at this block; skipped"); return; }
        liq.liquidateAave(1, CBBTC, USDC, A_USER, A_DEBT, _cbbtcToUsdc(), 1e6);
        console2.log("Aave replay (Balancer 0% loan): profit USDC (6dp) =", IERC20(USDC).balanceOf(address(liq)));
    }
    function test_Aave_RevertsWhenMinProfitTooHigh() public {
        _fork(A_BLOCK - 1);
        vm.expectPartialRevert(FlashLiquidator.NotProfitable.selector);
        liq.liquidateAave(0, CBBTC, USDC, A_USER, A_DEBT, _cbbtcToUsdc(), 10_000e6);
    }
    function test_Aave_RevertsAfterRealLiquidatorWentFirst() public {
        _fork(A_BLOCK + 1);      // the real bot already took it -> position healthy / smaller
        vm.expectRevert();
        liq.liquidateAave(0, CBBTC, USDC, A_USER, A_DEBT, _cbbtcToUsdc(), 1e6);
    }

    // ============================================================ Moonwell (0% Morpho flash loan)
    function test_Moonwell_ReplayRealLiquidation_Profits() public {
        _fork(W_BLOCK - 1);
        uint256 g = gasleft();
        liq.liquidateMoonwell(0, MW_USDC, MW_CBBTC, W_BORROWER2, W_REPAY2, _cbbtcToUsdc(), 1e6);
        uint256 used = g - gasleft();
        uint256 profit = IERC20(USDC).balanceOf(address(liq));
        console2.log("Moonwell replay: profit USDC (6dp) =", profit);
        console2.log("Moonwell replay: gas used =", used);
        assertGt(profit, 1e6);
        assertEq(IERC20(MW_CBBTC).balanceOf(address(liq)), 0, "all mTokens redeemed");
    }
    function test_Moonwell_RevertsWhenMinProfitTooHigh() public {
        _fork(W_BLOCK - 1);
        vm.expectPartialRevert(FlashLiquidator.NotProfitable.selector);
        liq.liquidateMoonwell(0, MW_USDC, MW_CBBTC, W_BORROWER2, W_REPAY2, _cbbtcToUsdc(), 10_000e6);
    }
    function test_Moonwell_RevertsAfterRealLiquidatorWentFirst() public {
        _fork(W_BLOCK + 1);
        vm.expectRevert();
        liq.liquidateMoonwell(0, MW_USDC, MW_CBBTC, W_BORROWER2, W_REPAY2, _cbbtcToUsdc(), 1e6);
    }
    function test_Moonwell_RevertsWhenCollateralMarketHasNoCash() public {
        _fork(W_NOCASH_BLOCK - 1);
        vm.expectRevert(abi.encodeWithSelector(FlashLiquidator.ProtocolError.selector, 1014)); // redeem: TOKEN_INSUFFICIENT_CASH
        liq.liquidateMoonwell(0, MW_USDC, MW_WETH, W_BORROWER, W_REPAY, _wethToUsdc(), 1e6);
    }
}
