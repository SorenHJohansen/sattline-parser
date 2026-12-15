"Syntax version 2.23, date: 2026-08-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-08-19-12:00:00.000, name: RepeatedModuleDefBlocks"
(* EDGE CASE: a module body may repeat ModuleDef and ModuleCode sections. The
   sections are kept in source order on the model, including both layout blocks
   and both code blocks.
   Expected: strict syntax-check passes. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   LowerA: integer  := 0;
   UpperB: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Lower COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      LowerA = LowerA + 1;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Upper COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      UpperB = UpperB + 1;
ENDDEF (*BasePicture*);
