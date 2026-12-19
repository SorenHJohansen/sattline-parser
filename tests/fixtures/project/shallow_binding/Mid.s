"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Mid"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Panel = RECORD DateCode_ 1
      Clock: Timer;
   ENDDEF (*Panel*);

TYPEDEFINITIONS
   Viewer = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      p: Panel;
   LOCALVARIABLES
      Shown: boolean;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Viewer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shown = p.Clock.CustomFlag;
   ENDDEF (*Viewer*);

LOCALVARIABLES
   LocalTimer: Timer;
   LocalShown: boolean;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Local COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   LocalShown = LocalTimer.CustomFlag;

ENDDEF (*BasePicture*);
