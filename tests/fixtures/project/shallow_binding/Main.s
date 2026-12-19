"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   p: Panel;
   TargetShown: boolean;

SUBMODULES
   Display Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : Viewer;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Target COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   TargetShown = p.Clock.CustomFlag;

ENDDEF (*BasePicture*);
