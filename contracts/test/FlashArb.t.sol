// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test, console2} from "forge-std/Test.sol";
import {FlashArb, IERC20, IV3Router} from "../src/FlashArb.sol";

/*
  Runs against a LOCAL COPY (fork) of Arbitrum One. Nothing is sent to the real
  chain; all balances below are fake ones created inside the simulation.

  Run:  ARB_RPC=https://arb1.arbitrum.io/rpc forge test -vv
*/
contract FlashArbForkTest is Test {
    // Arbitrum One addresses (verified on-chain)
    address constant AAVE_POOL = 0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address constant UNI_ROUTER02 = 0x68b3465833fb72A70ecDF485E0e4C7bD8665Fc45;
    address constant SUSHI_V2_ROUTER = 0x1b02dA8Cb0d097eB8D57A175b88c7D8b47997506;
    address constant WETH = 0x82aF49447D8a07e3bd95BD0d56f35241523fBab1;
    address constant USDC = 0xaf88d065e77c8cC2239327C5EDb3A432268e5831;

    FlashArb arb;
    address owner = address(this);

    function setUp() public {
        string memory rpc = vm.envOr("ARB_RPC", string("https://arb1.arbitrum.io/rpc"));
        uint256 blk = vm.envOr("FORK_BLOCK", uint256(0));
        if (blk == 0) vm.createSelectFork(rpc);
        else vm.createSelectFork(rpc, blk);
        arb = new FlashArb(AAVE_POOL);
    }

    function _v3(uint24 fee) internal pure returns (FlashArb.Leg memory) {
        return FlashArb.Leg({kind: FlashArb.DexKind.V3_ROUTER02, router: UNI_ROUTER02, fee: fee});
    }

    /// 1) Normal market: buying on one Uniswap pool and selling on another loses
    ///    money (fees), so the whole transaction must revert. Nothing is lost but gas.
    function test_RevertsWhenUnprofitable() public {
        vm.expectPartialRevert(FlashArb.NotProfitable.selector);
        arb.execute(USDC, WETH, 10_000e6, _v3(3000), _v3(500), 0);
        assertEq(IERC20(USDC).balanceOf(address(arb)), 0, "nothing should change");
    }

    /// Same idea, across two different DEXes (Uniswap V3 -> SushiSwap V2).
    function test_RevertsWhenUnprofitable_CrossDex() public {
        FlashArb.Leg memory sushi = FlashArb.Leg({kind: FlashArb.DexKind.V2_ROUTER, router: SUSHI_V2_ROUTER, fee: 0});
        vm.expectPartialRevert(FlashArb.NotProfitable.selector);
        arb.execute(USDC, WETH, 5_000e6, _v3(500), sushi, 0);
    }

    /// 2) Mechanics: we CREATE a price gap inside the simulation by having a
    ///    "whale" dump WETH into the small Uniswap 0.3% pool, making WETH cheap
    ///    there. Then the bot borrows USDC, buys cheap WETH on the 0.3% pool,
    ///    sells it on the big 0.05% pool, repays Aave + 0.05% fee and keeps profit.
    function test_ProfitableArbAfterPriceShock() public {
        address whale = makeAddr("whale");
        deal(WETH, whale, 40 ether);
        vm.startPrank(whale);
        IERC20(WETH).approve(UNI_ROUTER02, type(uint256).max);
        IV3Router(UNI_ROUTER02).exactInputSingle(
            IV3Router.ExactInputSingleParams(WETH, USDC, 3000, whale, 40 ether, 0, 0)
        );
        vm.stopPrank();

        // Try a few loan sizes; the best one depends on how big the dislocation is.
        uint256[4] memory sizes = [uint256(2_000e6), 5_000e6, 10_000e6, 20_000e6];
        uint256 bestProfit;
        uint256 bestSize;
        for (uint256 i; i < sizes.length; i++) {
            uint256 snap = vm.snapshotState();
            try arb.execute(USDC, WETH, sizes[i], _v3(3000), _v3(500), 0) {
                uint256 p = IERC20(USDC).balanceOf(address(arb));
                console2.log("loan size USDC", sizes[i] / 1e6, "-> profit (USDC x1e6)", p);
                if (p > bestProfit) (bestProfit, bestSize) = (p, sizes[i]);
            } catch {
                console2.log("loan size USDC", sizes[i] / 1e6, "-> reverted (not profitable)");
            }
            vm.revertToState(snap);
        }
        assertGt(bestProfit, 0, "expected a profitable size after the shock");

        // Do it for real (in the simulation) with the best size, measure gas, withdraw.
        uint256 g = gasleft();
        arb.execute(USDC, WETH, bestSize, _v3(3000), _v3(500), 0);
        console2.log("gas used by execute()", g - gasleft());
        uint256 profit = IERC20(USDC).balanceOf(address(arb));
        address me = makeAddr("me");
        arb.withdraw(USDC, me);
        assertEq(IERC20(USDC).balanceOf(me), profit);
        console2.log("withdrawn profit USDC (x1e6)", profit);
    }

    /// 3) minProfit guard: demanding more profit than exists must revert.
    function test_MinProfitGuard() public {
        address whale = makeAddr("whale");
        deal(WETH, whale, 40 ether);
        vm.startPrank(whale);
        IERC20(WETH).approve(UNI_ROUTER02, type(uint256).max);
        IV3Router(UNI_ROUTER02).exactInputSingle(IV3Router.ExactInputSingleParams(WETH, USDC, 3000, whale, 40 ether, 0, 0));
        vm.stopPrank();
        vm.expectPartialRevert(FlashArb.NotProfitable.selector);
        arb.execute(USDC, WETH, 5_000e6, _v3(3000), _v3(500), 1_000_000e6); // want $1M profit: impossible
    }

    /// 4) Only the owner can trigger trades or withdraw.
    function test_OnlyOwner() public {
        address stranger = makeAddr("stranger");
        vm.startPrank(stranger);
        vm.expectRevert(FlashArb.NotOwner.selector);
        arb.execute(USDC, WETH, 1_000e6, _v3(3000), _v3(500), 0);
        vm.expectRevert(FlashArb.NotOwner.selector);
        arb.withdraw(USDC, stranger);
        vm.stopPrank();
    }

    /// 5) Nobody can call the Aave callback directly to trick the contract.
    function test_CallbackOnlyFromAave() public {
        vm.expectRevert(FlashArb.NotAave.selector);
        arb.executeOperation(USDC, 1, 0, address(arb), "");
    }
}
