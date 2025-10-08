"""
Max Efficiency with Material Upgrades Algorithm
Combines the AMBP packing efficiency from Max Utilisation with material upgrade logic from Upgrader
"""

import logging
import time
from typing import List, Dict, Tuple, Optional
from data_models import Part, Board, MaterialDetails
from optimization_max_utilisation import (
    _place_parts_on_board_guillotine,
    optimize_half_boards,
    HALF_BOARD_CONFIG
)

logger = logging.getLogger(__name__)


def get_grade_level(core_name: str, core_db: Dict) -> int:
    """Get the grade level for a core material."""
    if core_name not in core_db:
        return 0
    return core_db[core_name].get('grade_level', 0)


def can_upgrade_material(requested_material_details: MaterialDetails, 
                         offcut_material_details: MaterialDetails, 
                         core_db: Dict) -> bool:
    """Check if material upgrade is allowed."""
    
    try:
        # Must match top and bottom laminates exactly
        if (requested_material_details.top_laminate_name != offcut_material_details.top_laminate_name or
            requested_material_details.bottom_laminate_name != offcut_material_details.bottom_laminate_name):
            return False
        
        # Thickness must match exactly for core upgrades
        if requested_material_details.thickness != offcut_material_details.thickness:
            return False
        
        # No core material downgrade allowed
        requested_grade = get_grade_level(requested_material_details.core_name, core_db)
        offcut_grade = get_grade_level(offcut_material_details.core_name, core_db)
        
        if offcut_grade < requested_grade:
            return False
        
        return True
    except Exception as e:
        logger.debug(f"Upgrade check failed: {e}")
        return False


def get_material_variants_with_upgrade(base_material_details: MaterialDetails, 
                                      user_upgrade_sequence: List[str], 
                                      core_db: Dict) -> List[MaterialDetails]:
    """Create material variants following user-defined upgrade sequence with thickness matching."""
    
    variants = [base_material_details]
    try:
        original_grade = get_grade_level(base_material_details.core_name, core_db)
        
        for core_name in user_upgrade_sequence:
            if core_name not in core_db:
                continue
            
            # Check thickness compatibility
            if core_db[core_name].get('Thickness (mm)') != base_material_details.thickness:
                logger.debug(f"Skipping upgrade {core_name}: thickness mismatch "
                           f"({core_db[core_name].get('Thickness (mm)')} != {base_material_details.thickness})")
                continue
            
            upgrade_grade = get_grade_level(core_name, core_db)
            if upgrade_grade <= original_grade:
                continue
            
            # Create upgraded material string maintaining top and bottom laminates
            upgraded_material_string = (f"{base_material_details.top_laminate_name}_"
                                      f"{base_material_details.thickness}{core_name}_"
                                      f"{base_material_details.bottom_laminate_name}")
            
            try:
                upgraded_material = MaterialDetails(upgraded_material_string)
                variants.append(upgraded_material)
            except Exception as e:
                logger.warning(f"Could not create upgrade variant for {core_name}: {e}")
    except Exception as e:
        logger.error(f"Error creating material variants: {e}")
    
    return variants


def _create_board_for_material(material_details: MaterialDetails, core_db: Dict, kerf: float) -> Board:
    """Create a board with proper dimensions from core database."""
    
    # Extract core material name
    core_name = None
    
    if hasattr(material_details, 'core_name'):
        core_name = material_details.core_name
    
    # Parse from material details string
    if not core_name:
        material_str = str(material_details)
        for core in core_db.keys():
            if core in material_str:
                core_name = core
                break
    
    # Fallback to first available
    if not core_name:
        core_name = list(core_db.keys())[0]
    
    # Get board dimensions from database
    if core_name in core_db:
        core_data = core_db[core_name]
        
        length = (core_data.get('Standard Length (mm)') or 
                 core_data.get('length') or 
                 core_data.get('Length') or 
                 2420)
        
        width = (core_data.get('Standard Width (mm)') or 
                core_data.get('width') or 
                core_data.get('Width') or 
                1200)
    else:
        length, width = 2420, 1200
    
    board_id = f"Board_{core_name}"
    return Board(board_id, material_details, length, width, kerf)


def run_max_efficiency_with_upgrades_optimization(
    parts: List[Part], 
    core_db: Dict, 
    laminate_db: Dict, 
    user_upgrade_sequence_str: str,
    kerf: float = 4.4
) -> Tuple[List[Board], List[Part], List[Dict], float, float]:
    """
    Max Efficiency optimization with material upgrades.
    Uses AMBP packing logic with intelligent material upgrade capability.
    """
    logger.info(f"Starting Max Efficiency with Upgrades optimization for {len(parts)} parts")
    
    # Parse user upgrade sequence
    user_upgrade_sequence = [name.strip() for name in user_upgrade_sequence_str.split(',') if name.strip()]
    logger.info(f"User upgrade sequence: {user_upgrade_sequence}")
    
    boards = []
    unplaced_parts = []
    upgrade_summary = []
    initial_cost = 0.0
    final_cost = 0.0
    
    # Sort parts by area (largest first) for better packing
    sorted_parts = sorted(parts, key=lambda p: p.requested_length * p.requested_width, reverse=True)
    
    # Process parts with upgrade-aware placement
    for part in sorted_parts:
        placed = False
        
        # Create material variants (original + compatible upgrades)
        material_variants = get_material_variants_with_upgrade(
            part.material_details, user_upgrade_sequence, core_db
        )
        
        # Try existing boards first (with upgrade compatibility)
        for variant_material in material_variants:
            if placed:
                break
                
            compatible_boards = [
                board for board in boards 
                if can_upgrade_material(part.material_details, board.material_details, core_db)
            ]
            
            for board in compatible_boards:
                # Try to place on existing board using AMBP logic
                test_parts = [part]
                newly_placed = _place_parts_on_board_guillotine(test_parts, board, kerf)
                
                if newly_placed and part.id in {p.id for p in newly_placed}:
                    # Track upgrade if material changed
                    if part.assigned_material_details and \
                       part.assigned_material_details.full_material_string != part.material_details.full_material_string:
                        upgrade_summary.append({
                            'Part ID': part.id,
                            'Original Material': part.material_details.full_material_string,
                            'Upgraded Material': part.assigned_material_details.full_material_string
                        })
                    placed = True
                    break
        
        # If not placed on existing boards, create new board
        if not placed:
            for variant_material in material_variants:
                new_board = _create_board_for_material(variant_material, core_db, kerf)
                
                # Try to place part on new board
                test_parts = [part]
                newly_placed = _place_parts_on_board_guillotine(test_parts, new_board, kerf)
                
                if newly_placed and part.id in {p.id for p in newly_placed}:
                    boards.append(new_board)
                    
                    # Track upgrade if material changed
                    if part.assigned_material_details and \
                       part.assigned_material_details.full_material_string != part.material_details.full_material_string:
                        upgrade_summary.append({
                            'Part ID': part.id,
                            'Original Material': part.material_details.full_material_string,
                            'Upgraded Material': part.assigned_material_details.full_material_string
                        })
                    placed = True
                    break
        
        # If still not placed, add to unplaced list
        if not placed:
            unplaced_parts.append(part)
            logger.warning(f"Could not place part {part.id}")
    
    # Apply half-board optimization for low-utilization boards
    logger.info(f"Starting half-board optimization with {len(boards)} boards")
    logger.info(f"Checking {len(boards)} boards for half-board optimization (threshold: <{HALF_BOARD_CONFIG['low_utilization_threshold']}%)")
    
    start_time = time.time()
    boards, half_board_savings = optimize_half_boards(boards, kerf, core_db, laminate_db)
    optimization_time = time.time() - start_time
    logger.info(f"Half-board optimization completed in {optimization_time:.1f}s - saved {len(half_board_savings)} half-boards")
    
    # Add half-board savings to upgrade summary
    if half_board_savings:
        for idx, saved in enumerate(half_board_savings):
            upgrade_summary.append({
                'Half Board': f"Saved_{idx+1}",
                'Details': str(saved)
            })
    
    logger.info(f"Max Efficiency with Upgrades optimization completed: {len(boards)} boards, {len(unplaced_parts)} unplaced")
    return boards, unplaced_parts, upgrade_summary, initial_cost, final_cost
